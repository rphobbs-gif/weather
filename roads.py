"""Collects Montana road reports (and British weather warnings) for Big Sky Weather. GitHub runs this on a schedule (see .github/workflows/roads.yml).
It reads the Montana Department of Transportation's public files, keeps what is near Polson, and writes roads.json.
It also copies the Met Office's regional weather-warning feeds, which the app cannot read directly from the phone."""
import html, json, math, os, re, sys, time, urllib.request
from datetime import datetime, timezone

HOME = (47.6936, -114.1632)                      # Polson
MY_ROADS = ["US-93", "MT-35", "MT-28", "I-90"]   # the highways to follow
MY_ROADS_MILES = 110                             # how far out to report trouble on those highways
OTHER_MILES = 60                                 # how far out to report trouble on any other state road
BASE = "https://mt.cdn.iteris-atis.com/geojson/icons/metadata/icons.{}.geojson"
REPORT = "https://mt-east.s3.amazonaws.com/rms/area_detail.html"
# US-93 south of Missoula is left out; I-90 is kept only from the Idaho line to Drummond.
SKIP_93 = r"LOST TRAIL|SULA|CONNER|HAMILTON|STEVENSVILLE|FLORENCE"
KEEP_90 = r"LOOKOUT|TAFT|HAUGAN|REGIS|SUPERIOR|TARKIO|ALBERTON|FRENCHTOWN|BONNER|BEAVERTAIL|BEARMOUTH"


def get(url):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "BigSkyWeather (personal, non-commercial)"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8-sig", "replace")
        except Exception as e:                   # noqa: BLE001
            err = e
            time.sleep(4 * (attempt + 1) if not os.environ.get("TEST") else 0)
    raise err


def plain(s):
    s = re.sub(r"<br\s*/?>|</p>", ". ", s or "", flags=re.I)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    s = re.sub(r"\s+", " ", s).strip()
    return re.sub(r"\s*\.(\s*\.)+", ".", s).strip(" .") + "." if s else ""


def where(lat, lon):
    """Straight-line miles and compass direction from Polson."""
    p1, p2, dl = math.radians(HOME[0]), math.radians(lat), math.radians(lon - HOME[1])
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    miles = 3958.8 * 2 * math.asin(math.sqrt(a))
    b = math.degrees(math.atan2(math.sin(dl) * math.cos(p2),
                                math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)))
    return miles, ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"][round(b / 45) % 8]


def kind_of(layer, blob):
    # Set aside closed lanes, ramps and so on, so that they don't count as a closed road.
    b = re.sub(r"\b(lanes?|shoulders?|ramps?|exits?|rest areas?|sidewalks?|turnouts?)\b( is| are| will be)? (closed|closures?)", " ", blob, flags=re.I)
    b = re.sub(r"\b(no|without)( road| full)? closures?\b|\bnot closed\b", " ", b, flags=re.I)
    if re.search(r"\bclosed\b|\bclosures?\b|\bimpassable\b|\broad(way)? (is )?blocked|\ball lanes (are )?blocked", b, re.I):
        return "closure"
    if re.search(r"\bblocked\b|\bblocking\b", b, re.I):
        return "blocked"
    if re.search(r"\bchains?\b", b, re.I):
        return "chains"
    if layer == "construction":
        return "roadwork"
    if re.search(r"crash|accident|collision", b, re.I):
        return "crash"
    return "warning"


def events(layer):
    out = []
    for f in json.loads(get(BASE.format(layer)))["features"]:
        p, g = f.get("properties") or {}, f.get("geometry") or {}
        try:
            c = g["coordinates"]
            while isinstance(c[0], list):
                c = c[len(c) // 2]
            lon, lat = float(c[0]), float(c[1])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        road = (p.get("route") or "").strip()
        miles, direction = where(lat, lon)
        if miles > (MY_ROADS_MILES if road in MY_ROADS else OTHER_MILES):
            continue
        text = plain(p.get("report"))
        kind = kind_of(layer, " ".join([p.get("headline") or "", text, plain(p.get("enhanced_report"))]))
        if layer == "restrictions" and kind not in ("closure", "chains", "blocked"):
            continue                             # width and height limits only matter to large trucks
        text = re.sub(r"^(Travelers can expect the following|The following road construction project is in progress|Restrictions include):\s*", "", text)
        out.append({"road": road, "place": p.get("location_description") or road, "kind": kind,
                    "planned": layer == "construction", "text": text[:1].upper() + text[1:],
                    "miles": round(miles), "dir": direction, "since": p.get("last_update")})
    return out


SMALL = {"to", "of", "the", "with", "and", "over", "at", "side"}


def pretty(s):
    s = re.sub(r"\bJCT\b\.?", "junction", s, flags=re.I)
    s = re.sub(r"\bCRK\b", "Creek", s, flags=re.I)
    words = []
    for i, w in enumerate(s.split()):
        if re.search(r"\d", w) or re.fullmatch(r"(US|MT|I|S)", w):
            words.append(w)
        elif w.lower() in SMALL | {"junction", "miles", "mile", "north", "south", "east", "west"} and i:
            words.append(w.lower())
        else:
            words.append("-".join(x.capitalize() for x in w.split("-")))
    return " ".join(words)


def conditions():
    page = get(REPORT)
    when = re.search(r'class="reportDate">([^<]+)<', page)
    out = {r: [] for r in MY_ROADS}
    parts = re.split(r"<h3[^>]*>\s*([^<]+?)\s*</h3>", page)
    for road, body in zip(parts[1::2], parts[2::2]):
        if road not in out:
            continue
        for dl in re.findall(r"<dl>(.*?)</dl>", body, re.S):
            name = re.search(r"<dt>(.*?)</dt>", dl, re.S)
            if not name:
                continue
            name = html.unescape(name.group(1)).strip()
            if road == "US-93" and re.search(SKIP_93, name, re.I):
                continue
            if road == "I-90" and not re.search(KEEP_90, name, re.I):
                continue
            c = [html.unescape(x).strip().capitalize() for x in re.findall(r"<dd>(.*?)</dd>", dl, re.S)]
            out[road].append({"name": pretty(name), "c": [x for x in c if x]})
    if not any(out.values()):
        raise ValueError("the road report's layout has changed")
    return (when.group(1).strip() if when else ""), out


UK_REGIONS = ["os", "he", "gr", "st", "ta", "dg", "ni", "wl", "nw", "ne", "yh", "wm", "em", "ee", "sw", "se"]
UK_FEED = "https://weather.metoffice.gov.uk/public/data/PWSCache/WarningsRSS/Region/{}"


def uk_warnings():
    """Met Office severe-weather warnings, region by region (see weather.metoffice.gov.uk/guides/rss)."""
    out, failed = {}, 0
    for code in UK_REGIONS:
        try:
            feed = get(UK_FEED.format(code))
        except Exception as e:                   # noqa: BLE001
            failed += 1
            print(f"::warning::Met Office {code}: {e}")
            continue
        title = re.search(r"<channel>.*?<title>(.*?)</title>", feed, re.S)
        name = html.unescape(title.group(1)).replace("Met Office warnings for ", "").strip() if title else code
        items = []
        for it in re.findall(r"<item>(.*?)</item>", feed, re.S):
            def tag(t):
                m = re.search(rf"<{t}>(.*?)</{t}>", it, re.S)
                v = m.group(1) if m else ""
                v = re.sub(r"^<!\[CDATA\[|\]\]>$", "", v.strip())
                return v
            items.append({"title": plain(html.unescape(tag("title"))).rstrip("."), "text": re.sub(r"\s+([.,;:])", r"\1", plain(html.unescape(tag("description")))),
                          "link": html.unescape(tag("link")).strip(), "published": tag("pubDate")})
        out[code] = {"name": name, "items": items}
    if failed == len(UK_REGIONS):
        raise ValueError("no Met Office feed could be read")
    return out


def main(path):
    ev, ok, reported, cond = [], {}, "", {}
    for layer in ("events", "restrictions", "construction"):
        try:
            ev += events(layer)
            ok[layer] = True
        except Exception as e:                   # noqa: BLE001
            ok[layer] = False
            print(f"::warning::{layer}: {e}")
    try:
        reported, cond = conditions()
        ok["conditions"] = True
    except Exception as e:                       # noqa: BLE001
        ok["conditions"] = False
        print(f"::warning::conditions: {e}")
    uk = None
    try:
        uk = uk_warnings()
        ok["uk"] = True
    except Exception as e:                       # noqa: BLE001
        ok["uk"] = False
        print(f"::warning::uk: {e}")
    if not any(ok.values()):
        print("Nothing could be read; keeping the previous file.")   # the app shows how old it is
        return
    order = ["closure", "blocked", "chains", "crash", "warning", "roadwork"]
    ev.sort(key=lambda e: (order.index(e["kind"]), e["miles"]))
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        json.dump({"made": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": ok,
                   "events": ev, "reported": reported, "conditions": cond, "uk": uk}, f, indent=1)
    print(f"{len(ev)} reports, {sum(map(len, cond.values()))} stretches of road")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "out/roads.json")

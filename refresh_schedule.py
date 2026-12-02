#!/usr/bin/env python3
"""Fetch public schedules, verify source alignment, and update the standalone guide."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import partial
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from tempfile import NamedTemporaryFile

GUIDE = Path(__file__).with_name("taiwan-tv-guide.html")
PACKAGE = "https://www.sling.com/international/eastasian/taiwanese"
ETTV = "https://www.ettvamerica.com/Schedule/Schedule?Id=203"
PACIFIC = ZoneInfo("America/Los_Angeles")
SLING = "https://watch.sling.com/1/channel/"
# Sling serves its machine-readable public schedule on its search-index representation.
INDEX_AGENT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
# ID, Sling guide label, broadcaster label, Sling page, matching independent guide
CHANNELS = [
    ("formosa", "Formosa TV", "民視", "19062957d5e14f38845c8280be7ef0f8", "FTVTW"),
    ("cts", "CTS America", "華視美洲台", "ff46cf2c797b49149fbb54e153a92dfe", "CTSI"),
    ("china", "ET China", "東森中國台", "d600c976fbbe414aa82a492ed113a2ff", None),
    ("drama", "ET Drama", "東森戲劇台", "ba23b981a0c24cf18b610b766aa03c10", None),
    ("financial", "ET Financial News", "東森財經台", "ba96bff5c0604d3d9bc4e6209586b683", None),
    ("global", "ET Global", "東森衛視台", "e0496439b66a4a658d37ef663cab8912", None),
    ("news", "ET News", "東森新聞台", "7c78b6a4b04e44aab210a18e7d1fd377", None),
    ("iciti", "iCiTi", "美國城市電視", None, None),
    ("seti", "SETi", "三立國際台", "c5b3b48d42534d658951dadd70758123", "SETINTL"),
    ("skylink", "Skylink Television", "天下衛視", "c450a02f2422488d92e5e34b7d459499", None),
    ("ttv", "TTV", "台視", "4c03252af30c4952b5baa4142f0eb3db", "TTV"),
    ("tvbs", "TVBS", "TVBS 亞洲台", "9e10f667b7a749a9a5720c9799d7ef6f", None),
    ("ustv", "USTV", "非凡電視", "082f1547323d4be5b9270ea87a324f11", None),
    ("yoyo", "Yoyo TV", "東森幼幼台", "97a06de0074d483e8cdf8d1c44fa086d", None),
]
ETTV_ROWS = {2: "news", 3: "drama", 4: "global", 5: "china", 6: "yoyo", 7: "financial"}
ETTV_GRID = "https://www.ettvamerica.com/Schedule/ScheduleList.cshtml"
ETTV_ENTRY = re.compile(
    r'<div style="grid-row: (\d); grid-column: [^"]+">\s*<a class="ScheduleLink"[^>]*>\s*'
    r'<div class="ScheduleDiv"[^>]*>\s*<span class="ScheduleTitle"[^>]*>(.*?)</span>\s*'
    r'<br\s*/?>\s*<span[^>]*>(\d{1,2}:\d{2} [AP]M) ~ (\d{1,2}:\d{2} [AP]M)</span>',
    re.S,
)
EMBEDDED = re.compile(r'(<script id="schedule-data" type="application/json">).*?(</script>)', re.S)
EPISODE_PREFIX = re.compile(r"^S\d+ E\d+:\s*")
KNOWN_TITLES = {
    ("formosa", "Billionaire Story"): ("市井豪門", "https://pavilion.taicca.tw/portfolio-item/billionaire-story/"),
    ("formosa", "Taiwan No. 1"): ("台灣那麼旺", "https://program.ftv.com.tw/even/host/2018/"),
    ("formosa", "Good Luck"): ("好運來", "https://pavilion.taicca.tw/portfolio-item/everybody-needs-good-luck/"),
    ("formosa", "Variety Get Together"): ("綜藝大集合", "https://pavilion.taicca.tw/portfolio-item/variety-get-together/"),
    ("formosa", "Taiwan History"): ("台灣演義", "https://www.ftvnews.com.tw/video/detail/92EtLqwB1j0"),
    ("cts", "BaoQingTain"): ("包青天", "https://news.cts.com.tw/cts/entertain/202110/202110292060593.html"),
    ("seti", "Hot Door Night"): ("綜藝大熱門", "https://www.youtube.com/channel/UCkELMMBdy4gPj6ooQwYJ-yg"),
    ("ttv", "The Million Dollars Primary School"): ("百萬小學堂", "https://www.ttv.com.tw/videocity/videolist.asp?sid=360"),
    ("seti", "Blessing of Formosa"): ("寶島神很大", "https://pavilion.taicca.tw/portfolio-item/blessing-of-formosa/"),
    ("seti", "The Borderless World"): ("消失的國界", "https://www.settv.com.tw/program/borderlessworld/en"),
    ("tvbs", "Chop Chop Show"): ("11點熱吵店", "https://ip.taicca.tw/ip/show.do?ip_id=232"),
    ("tvbs", "Queen"): ("女人我最大", "https://woman.tvbs.com.tw/"),
    ("tvbs", "Super Taste"): ("食尚玩家", "https://supertaste.tvbs.com.tw/"),
    ("tvbs", "Global Golden Line"): ("地球黃金線", "https://cars.tvbs.com.tw/"),
    ("tvbs", "All About Health 2.0"): ("健康2.0", "https://health.tvbs.com.tw/"),
    ("seti", "Stylish Man: The Chef"): ("型男大主廚", "https://www.settv.com.tw/program/stylish_man-the_chef"),
}
SERIES_SUMMARIES = {
    ("formosa", "Billionaire Story"): (
        "自幼由市場牛肉麵攤老闆收養的紫萍，以及努力改變命運的慧婷，在截然不同的處境中各自打拼。",
        "Zi-Ping grows up with her adoptive family in a noodle market, while Hui-Ting works to change her fortunes.",
        "https://pavilion.taicca.tw/portfolio-item/billionaire-story/",
    ),
}
# Generic third-party titles can carry synopses for an unrelated show.
AMBIGUOUS_REFERENCE_TITLES = {
    "englishnews", "aculinaryjourney", "letsdate", "ctsnews", "tobeannounced", "cartoons", "nightnews",
}
# Correct individually verified titles when the broadcaster's HTML loses a glyph.
ETTV_CORRECTIONS = {"朝雪?": "朝雪錄", "你是我的城池營?": "你是我的城池營壘"}
CHANNEL_ALIASES = {
    "formosa": ["FTV", "民視電視", "Bîn-sī", "bin5 si7"],
    "global": ["東森美洲衛視"],
    "iciti": ["美國城市衛視"],
    "seti": ["SET International"],
    "ttv": ["Taiwan Television", "臺視", "台灣電視", "臺灣電視", "Tâi-uân"],
    "tvbs": ["TVBS Asia"],
    "ustv": ["Unique Satellite Television", "非凡新聞"],
}


def site(url, user_agent="Mozilla/5.0"):
    request = Request(url, headers={"User-Agent": user_agent})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=15) as response:
                return response.read().decode("utf-8")
        except HTTPError as error:
            if attempt or error.code not in (408, 429, 500, 502, 503, 504):
                raise
        except (URLError, TimeoutError):
            if attempt:
                raise
        time.sleep(1)


def utc(value):
    date = datetime.fromisoformat(value) if isinstance(value, str) else value
    if date.utcoffset() is None:
        raise ValueError(f"Missing time zone: {value}")
    return date.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def broadcast_events(value):
    if isinstance(value, dict):
        if value.get("@type") == "BroadcastEvent":
            yield value
        else:
            for child in value.values():
                yield from broadcast_events(child)
    elif isinstance(value, list):
        for child in value:
            yield from broadcast_events(child)


class ListingPage(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.reading = False
        self.events = []
        self.cards = []
        self.feed(html)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.reading = True
        if attrs.get("data-program-title") and attrs.get("data-program-time"):
            self.cards.append((attrs["data-program-title"], attrs["data-program-time"],
                               attrs.get("data-program-description")))

    def handle_endtag(self, tag):
        if tag == "script":
            self.reading = False

    def handle_data(self, data):
        if self.reading:
            self.events.extend(broadcast_events(json.loads(data)))


def airing(channel, start, end, name, source, retrieved, chinese=False, description=None):
    start, end = utc(start), utc(end)
    if start >= end or not name.strip():
        raise ValueError("Invalid published airing")
    row = {
        "channel": channel,
        "start": start, "end": end,
        "titleZh" if chinese else "titleEn": name.strip(),
        "source": source, "retrievedAt": retrieved,
    }
    if isinstance(description, str) and description.strip():
        row["descriptionEn"] = description.strip()
    return row


def events(page, channel, source, stamp):
    return [
        airing(channel, e["startDate"], e["endDate"], e["name"], source, stamp,
               description=(e.get("broadcastOfEvent") or {}).get("description") or e.get("description"))
        for e in page.events
    ]


def fetch_sling(channel, stamp):
    ident, _, _, guid, _ = channel
    if guid is None:
        return []
    url = f"{SLING}{guid}/browse"
    rows = events(ListingPage(site(url, INDEX_AGENT)), ident, url, stamp)
    if ident == "tvbs":
        # Broadcaster confirms carriage. Sling's public metadata identifies its Freestream feed.
        for r in rows:
            r["reference"] = True
    return rows


def ettv_window(window, stamp):
    url = f"{ETTV_GRID}?Region=1&Provider=21&Y={window:%Y}&M={window:%m}&D={window:%d}&H={window:%H}"
    html = site(url)
    if not re.search(rf"<span>{window:%m/%d} \(P[SD]T\)</span>", html):
        raise ValueError("Unexpected ETTV guide date")
    rows = []
    for row, raw_title, start, end in ETTV_ENTRY.findall(html):
        channel = ETTV_ROWS.get(int(row))
        if not channel:
            continue
        start_time = datetime.strptime(start, "%I:%M %p").time()
        end_time = datetime.strptime(end, "%I:%M %p").time()
        title = unescape(raw_title.strip())
        title = ETTV_CORRECTIONS.get(title, title)
        for offset in (-1, 0, 1):
            day = window.date() + timedelta(days=offset)
            first = datetime.combine(day, start_time, PACIFIC)
            last = datetime.combine(day + timedelta(days=(end_time <= start_time)), end_time, PACIFIC)
            if first < window + timedelta(hours=3) and last > window:
                rows.append(airing(channel, first, last, title, ETTV, stamp, chinese=True))
    return rows


def forecast_cards(page, anchor, zone):
    # The source gives local dates without years. Choose the occurrence nearest its UTC anchor.
    card_time = re.compile(r"\w{3}, (\w{3} \d{1,2}) (\d{1,2}:\d{2} [AP]M) - (\d{1,2}:\d{2} [AP]M)")
    local_anchor = datetime.fromisoformat(anchor).astimezone(zone)
    for title, label, description in page.cards:
        match = card_time.fullmatch(label.strip())
        if not match:
            continue
        day_text, first_text, last_text = match.groups()
        candidates = [
            datetime.strptime(f"{year} {day_text} {first_text}", "%Y %b %d %I:%M %p").replace(tzinfo=zone)
            for year in (local_anchor.year - 1, local_anchor.year, local_anchor.year + 1)
            if day_text != "Feb 29" or year % 4 == 0
        ]
        start = min(candidates, key=lambda candidate: abs(candidate - local_anchor))
        last_time = datetime.strptime(last_text, "%I:%M %p").time()
        last_date = start.date() + timedelta(days=(last_time <= start.time()))
        yield title, start, datetime.combine(last_date, last_time, zone), description


def normalized(title):
    return re.sub(r"[\W_]+", "", EPISODE_PREFIX.sub("", title).casefold())


def forecast(channel, sling, stamp):
    ident, _, _, _, code = channel
    if not code or not sling:
        return []
    url = f"https://streamingtvguides.com/Channel/{code}"
    html = site(url)
    page = ListingPage(html)
    indexed = events(page, ident, url, stamp)
    zone_label = re.search(r"(?:Times shown| listings) in (UTC|[A-Za-z_]+/[A-Za-z_]+)\.", html)
    if not indexed:
        return []
    by_start = {row["start"]: row for row in indexed}
    shared = [(r, by_start[r["start"]]) for r in sling if r["start"] in by_start]
    agreement = [
        (a, b) for a, b in shared
        if a["end"] == b["end"] and normalized(a["titleEn"]) == normalized(b["titleEn"])
    ]
    if len(agreement) < 2 or len(agreement) != len(shared):
        return []
    cards = {}
    # If the page omits a zone, accept only a known zone validated against its UTC entries.
    zone_names = [zone_label[1]] if zone_label else ["UTC", "America/Chicago"]
    for name in zone_names:
        candidates = {
            row["start"]: row
            for title, start, end, description in forecast_cards(page, indexed[0]["start"], ZoneInfo(name))
            for row in [airing(ident, start, end, title, url, stamp, description=description)]
        }
        checked = [r for r in indexed if r["start"] in candidates]
        if len(checked) >= 10 and all(
            r["end"] == candidates[r["start"]]["end"] and
            normalized(r["titleEn"]) == normalized(candidates[r["start"]]["titleEn"]) for r in checked
        ):
            cards = candidates
            break
    # Do not project a guessed zone across a change in UTC offset.
    if not zone_label and cards:
        zone = ZoneInfo(name)
        offset = datetime.fromisoformat(indexed[0]["start"]).astimezone(zone).utcoffset()
        cards = {key: row for key, row in cards.items()
                 if datetime.fromisoformat(row["start"]).astimezone(zone).utcoffset() == offset
                 and datetime.fromisoformat(row["end"]).astimezone(zone).utcoffset() == offset}
    for row in [*cards.values(), *by_start.values()]:
        if normalized(row["titleEn"]) in AMBIGUOUS_REFERENCE_TITLES:
            row.pop("descriptionEn", None)
    for key, indexed_row in by_start.items():
        if key in cards and cards[key].get("descriptionEn") and not indexed_row.get("descriptionEn"):
            indexed_row["descriptionEn"] = cards[key]["descriptionEn"]
    for official, reference in agreement:
        if reference.get("descriptionEn") and not official.get("descriptionEn"):
            official["descriptionEn"] = reference["descriptionEn"]
            official["descriptionSource"] = url
    combined = {**cards, **by_start}
    return [
        {**r, "reference": True}
        for r in combined.values() if not any(
            r["start"] < official["end"] and r["end"] > official["start"] for official in sling
        )
    ]


def transliterate(strings):
    executable = shutil.which("uconv")
    if executable is None:
        executable = next((str(p) for p in (
            Path("/opt/homebrew/opt/icu4c/bin/uconv"), Path("/usr/local/opt/icu4c/bin/uconv")
        ) if p.is_file()), None)
    if not executable:
        print("ICU uconv is required to refresh pinyin. Install icu4c and retry.", file=sys.stderr)
        raise SystemExit(1)
    result = subprocess.run(
        [executable, "-x", "Han-Latin"], input="\n".join(strings),
        text=True, encoding="utf-8", capture_output=True, check=True,
    ).stdout.splitlines()
    return dict(zip(strings, result, strict=True))


def add_title_search(channels, rows, previous):
    for p in rows:
        name = EPISODE_PREFIX.sub("", p.get("titleEn", ""))
        official = KNOWN_TITLES.get((p["channel"], name))
        if official and "titleZh" not in p:
            p["titleZh"], p["titleSource"] = official
        summary = SERIES_SUMMARIES.get((p["channel"], name))
        if summary and not p.get("descriptionEn") and not p.get("descriptionZh"):
            p["descriptionZh"], p["descriptionEn"], p["descriptionSource"] = summary
            p["descriptionScope"] = "series"
        # Keep previously verified aliases supplied by the user or an earlier source check.
        old_aliases = previous.get((p["channel"], name), [])
        if old_aliases:
            p["aliases"] = sorted(set(p.get("aliases", []) + old_aliases))
    title_list = [p["titleZh"] for p in rows if p.get("titleZh")]
    words = sorted(set(title_list + [c["zh"] for c in channels]))
    readings = transliterate(words)
    for row, key in [(c, "zh") for c in channels] + [(p, "titleZh") for p in rows if p.get("titleZh")]:
        row["pinyin"] = readings[row[key]]


def safely(label, function, *args):
    try:
        return function(*args)
    except (ValueError, KeyError, OSError) as error:
        print(f"{label}: {error}", file=sys.stderr)
        return []


def same_station_merge(current, stored):
    """Keep saved airings outside the windows replaced by fresh source data."""
    return current + [
        old for old in stored
        if not any(row["start"] < old["end"] and row["end"] > old["start"] for row in current)
    ]


def extend_ettv(pool, local, stamp, old_rows, max_days):
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    hour = local.hour // 3 * 3
    edge = midnight + timedelta(hours=hour)
    channels = set(ETTV_ROWS.values())
    cached = {
        channel: [r for r in old_rows if r["channel"] == channel and r["source"] == ETTV and r["end"] > stamp]
        for channel in channels
    }
    seen = {}

    def probe(day):
        if day not in seen:
            window = midnight + timedelta(days=day, hours=12)
            seen[day] = safely(f"ETTV probe {window:%m/%d}", ettv_window, window, stamp)
        return {r["channel"] for r in seen[day]}

    windows = {edge}
    for channel in sorted(channels):
        saved = cached[channel]
        saved_through = max((datetime.fromisoformat(r["end"]).astimezone(PACIFIC) for r in saved), default=edge)
        lower = min(max_days - 1, max(0, (saved_through.date() - midnight.date()).days - 1))
        # Probe the next missing dates first. Step outward, then locate the boundary.
        upper = min(max_days, lower + 2)
        stride = 2
        while upper < max_days and channel in probe(upper):
            lower = upper
            stride *= 2
            upper = min(max_days, upper + stride)
        while upper - lower > 1:
            mid = (lower + upper) // 2
            if channel in probe(mid):
                lower = mid
            else:
                upper = mid
        # Also check the morning of the first day with no midday grid.
        until = midnight + timedelta(days=min(max_days, lower + 2), hours=3)
        boundaries = [(edge, datetime.fromisoformat(saved[0]["start"]).astimezone(PACIFIC))] if saved else []
        boundaries.extend(
            (datetime.fromisoformat(a["end"]).astimezone(PACIFIC),
             datetime.fromisoformat(b["start"]).astimezone(PACIFIC))
            for a, b in zip(saved, saved[1:]) if a["end"] < b["start"]
        )
        boundaries.append((saved_through, until))
        for start, end in boundaries:
            scan = max(edge, start.replace(hour=start.hour // 3 * 3, minute=0, second=0, microsecond=0))
            while scan < end:
                windows.add(scan)
                scan += timedelta(hours=3)
    # The day probes supply the noon windows without a second request.
    for day in seen:
        windows.discard(midnight + timedelta(days=day, hours=12))
    tasks = [pool.submit(safely, f"ETTV {w:%m/%d %H:%M}", ettv_window, w, stamp) for w in sorted(windows)]
    rows = [row for task in tasks for row in task.result()] + [row for batch in seen.values() for row in batch]
    result = []
    for channel, saved in cached.items():
        fresh = list({(r["start"], r["end"]): r for r in rows if r["channel"] == channel and r["end"] > stamp}.values())
        result.extend(same_station_merge(fresh, saved))
    return result


def refresh(html, days):
    old = json.loads(re.search(r'<script id="schedule-data" type="application/json">(.*?)</script>', html, re.S)[1])
    stamp = utc(datetime.now(timezone.utc))
    local = datetime.now(PACIFIC)
    with ThreadPoolExecutor(max_workers=6) as pool:
        sling_tasks = [pool.submit(safely, c[0], fetch_sling, c, stamp) for c in CHANNELS]
        ettv_rows = extend_ettv(pool, local, stamp, old["programs"], days)
        sling_sets = [t.result() for t in sling_tasks]
        reference_tasks = [
            pool.submit(safely, c[0] + " reference", forecast, c, sling, stamp)
            for c, sling in zip(CHANNELS, sling_sets, strict=True)
        ]
        reference_sets = [t.result() for t in reference_tasks]
    if not any(sling_sets) and not any(r["retrievedAt"] == stamp for r in ettv_rows):
        raise SystemExit("No public schedule data retrieved. The HTML file was left unchanged.")

    channels, programs, notes = [], [], {}
    old_aliases = {
        (r["channel"], EPISODE_PREFIX.sub("", r.get("titleEn", ""))): r["aliases"]
        for r in old["programs"] if r.get("aliases") and r.get("titleEn")
    }
    for channel, sling, reference in zip(CHANNELS, sling_sets, reference_sets, strict=True):
        ident, en, zh, guid, _ = channel
        url = f"{SLING}{guid}/browse" if guid else PACKAGE
        channels.append({"id": ident, "en": en, "zh": zh, "url": url, "aliases": CHANNEL_ALIASES.get(ident, [])})
        et = {(r["start"], r["end"]): r for r in ettv_rows if r["channel"] == ident}
        english = {}
        et_title_pairs = {}
        for r in sling:
            aligned = et.get((r["start"], r["end"]))
            if aligned:
                name = EPISODE_PREFIX.sub("", r["titleEn"])
                title = aligned["titleZh"]
                et_title_pairs.setdefault(title, set()).add(name)
                english[title] = (name, r["source"])
        # Only reuse a bilingual match when the pair is unambiguous across shared slots.
        for r in et.values():
            matched = english.get(r["titleZh"])
            if matched and len(et_title_pairs[r["titleZh"]]) == 1:
                r["titleEn"], r["titleSource"] = matched
        # Preserve the first-party broadcaster's full airings where Sling only has split entries.
        fresh = list(et.values()) + [
            r for r in sling if not any(e["start"] < r["end"] and e["end"] > r["start"] for e in et.values())
        ] + reference
        fresh = [r for r in fresh if r["end"] > stamp]
        verified = bool(fresh)
        stored = [
            r for r in old["programs"]
            if r["channel"] == ident and r["end"] > stamp and r["source"] != ETTV
        ]
        fresh = same_station_merge(fresh, stored)
        if et:
            note = ("東森美洲電視公布的 Sling 節目表。", "ETTV America’s schedule for Sling. English where matched.")
        elif reference or (verified and any(r.get("reference") for r in stored) and ident != "tvbs"):
            note = ("Sling 與第三方節目表。第三方場次已標記。", "Sling and a matched independent listing. Reference airings are labeled.")
        elif verified and ident == "tvbs":
            note = ("Sling 公開資料標示為 Freestream，付費頻道節目未核對。",
                    "Sling’s public Freestream schedule. The paid feed was not independently verified.")
        elif verified:
            note = ("Sling 公開節目表可能有空白時段。", "Sling’s public schedule is partial and may omit time slots.")
        else:
            note = (
                ("本次未取得新資料，顯示上次的節目表。", "Refresh failed for this channel. Showing the previous snapshot.")
                if fresh else ("尚無可核實的公開節目表。", "No current public Sling airings could be verified.")
            )
        # Ignore a duplicate start if an upstream source emitted the same slot twice.
        programs.extend({r["start"]: r for r in fresh}.values())
        notes[ident] = dict(zip(("zh", "en"), note, strict=True))

    add_title_search(channels, programs, old_aliases)
    return {
        "updatedAt": stamp,
        "channels": channels,
        "notes": notes,
        "programs": sorted(programs, key=lambda r: (r["start"], r["channel"])),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, choices=range(1, 91), default=90, metavar="1..90",
                        help="maximum number of days to probe for ETTV's published horizon")
    parser.add_argument("--output", type=Path, default=GUIDE, help="Write a separate refreshed HTML file")
    args = parser.parse_args()
    html = GUIDE.read_text(encoding="utf-8")
    data = refresh(html, args.days)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    updated, count = EMBEDDED.subn(lambda m: f"{m[1]}\n{payload}\n{m[2]}", html)
    if count != 1:
        raise SystemExit("Expected one embedded data block. The HTML file was left unchanged.")
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent,
                            prefix=".tv-guide-", suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(updated)
    try:
        if args.output.exists():
            temporary.chmod(args.output.stat().st_mode & 0o777)
        temporary.replace(args.output)
    finally:
        temporary.unlink(missing_ok=True)
    rows = data["programs"]
    print(f"Saved {len(rows)} airings across {len({r['channel'] for r in rows})}/{len(CHANNELS)} channels to {args.output}")


if __name__ == "__main__":
    main()

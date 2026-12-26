#!/usr/bin/env python3
"""Collect video-page metadata and observed MP4 URLs from configured search pages.

Only use where automated access and reuse of the videos are authorized.
Does not bypass anti-bot challenges or manufacture signed media URLs.
"""
import argparse
import html
import json
import logging
import os
import tempfile
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

from video_url import canonical_video_url

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.chrome.options import Options

LOG = logging.getLogger("superporn")
VIDEO_PATH = re.compile(r"^/(?:[a-z]{2}(?:-[a-z]{2})?/)?video/[^/?#]+/?$", re.I)
MEDIA_EXT = re.compile(r"\.mp4$", re.I)
URL_IN_HTML = re.compile(r"https?://[^\s\"'<>\\]+?\.mp4(?:\?[^\s\"'<>\\]*)?", re.I)
BAD_URL = ("_tpl_", ".m3u8", ".m4s", ".ts")
AD_HOSTS = (
    "doubleclick.net", "googlesyndication.com", "google-analytics.com",
    "googletagmanager.com", "adservice.google.com", "popads.net", "exoclick.com",
    "trafficjunky.net", "juicyads.com", "propellerads.com"
)


def clean(s):
    return html.unescape(str(s or "").replace("\\/", "/").replace("\\u0026", "&")).strip().rstrip("\\\"'<>);,")


def media_ok(url, cfg):
    url = clean(url)
    try:
        u = urlparse(url)
        hosts = cfg.get("allowed_media_hosts", ["cdnst.superporn.com"])
        host = (u.hostname or "").lower()
        # Media CDN is sharded: cdnst.superporn.com, cdnst7.superporn.com, etc.
        permitted = host in [str(h).lower() for h in hosts]
        if "cdnst.superporn.com" in hosts and re.fullmatch(r"cdnst\d*\.superporn\.com", host):
            permitted = True
        return (u.scheme == "https" and permitted
                and bool(MEDIA_EXT.search(u.path))
                and not any(x in u.path.lower() for x in BAD_URL))
    except (ValueError, TypeError):
        return False


def is_challenge(page):
    text = (page or "").lower()
    return any(k in text for k in (
        "just a moment...", "cf-challenge", "challenges.cloudflare.com",
        "performing security verification", "verify you are human"
    ))


def make_driver(cfg):
    opts = Options()
    opts.page_load_strategy = "eager"
    if cfg.get("headless", True):
        opts.add_argument("--headless=new")
    for arg in ("--no-sandbox", "--disable-dev-shm-usage", "--window-size=1365,900",
                "--mute-audio", "--disable-notifications", "--disable-popup-blocking"):
        opts.add_argument(arg)
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    driver = webdriver.Chrome(options=opts)  # Selenium Manager resolves ChromeDriver
    driver.set_page_load_timeout(int(cfg.get("page_load_timeout", 25)))
    driver.set_script_timeout(int(cfg.get("script_timeout", 12)))
    driver.execute_cdp_cmd("Network.enable", {})
    if cfg.get("block_ads", True):
        # Prevent tracker hosts without blocking media CDNs or the site's own JS.
        driver.execute_cdp_cmd("Network.setBlockedURLs", {
            "urls": [f"*://*.{domain}/*" for domain in AD_HOSTS]
        })
        LOG.info("Ads/tracker filter enabled (%d host patterns)", len(AD_HOSTS))
    return driver


def safe_page(driver, url):
    try:
        driver.get(url)
        return True
    except TimeoutException:
        LOG.warning("Page navigation timeout: %s; attempting partial page", url)
        return True


def network_mp4_urls(driver, cfg):
    result = []
    try:
        logs = driver.get_log("performance")
    except WebDriverException as exc:
        LOG.warning("Network log unavailable: %s", str(exc)[:150])
        return result
    for entry in logs:
        try:
            event = json.loads(entry["message"])["message"]
            params = event.get("params", {})
            if event.get("method") == "Network.requestWillBeSent":
                url = params.get("request", {}).get("url", "")
            elif event.get("method") == "Network.responseReceived":
                url = params.get("response", {}).get("url", "")
            else:
                continue
            if media_ok(url, cfg) and url not in result:
                result.append(clean(url))
        except (KeyError, ValueError, TypeError):
            continue
    return result


def page_mp4_urls(driver, cfg):
    """Return MP4s attached to the actual visible HTML5 player only.

    Do not scrape every MP4 in page HTML or Resource Timing: those collections
    also contain recommendation previews, ads, and unrelated page resources.
    """
    try:
        groups = driver.execute_script("""
            return Array.from(document.querySelectorAll('video'))
              .filter(v => v.getClientRects().length)
              .map(v => {
                const rect = v.getBoundingClientRect();
                const current = v.currentSrc || '';
                const sources = current ? [current] :
                  [v.getAttribute('src'),
                   ...Array.from(v.querySelectorAll('source')).map(s =>
                     s.getAttribute('src'))].filter(Boolean);
                return {area: Math.max(0, rect.width) * Math.max(0, rect.height),
                        urls: sources};
              })
              .sort((a, b) => b.area - a.area);
        """) or []
    except WebDriverException:
        return []

    # Use only the largest visible player; never merge sources from adverts or
    # other video elements into the requested video's candidate list.
    if not groups:
        return []
    found = []
    for raw in groups[0].get("urls", []):
        url = urljoin(driver.current_url, raw)
        if media_ok(url, cfg) and url not in found:
            found.append(clean(url))
    return found


def claim_stream_url(stream_owners, stream_url, page_url):
    """Claim a stream for one page; reject reuse by a different page."""
    owner = stream_owners.get(stream_url)
    if owner and owner != page_url:
        return False
    stream_owners[stream_url] = page_url
    return True


def choose_page_media(player_urls, network_urls):
    """Choose only a stream unambiguously associated with the current page.

    Prefer the visible player's currentSrc/source. Network capture is a
    fallback only when exactly one distinct MP4 was observed for this page.
    Ambiguous pages are left unresolved rather than silently mis-mapped.
    """
    player_urls = list(dict.fromkeys(clean(u) for u in player_urls if u))
    if player_urls:
        return select_media(player_urls)
    network_urls = list(dict.fromkeys(clean(u) for u in network_urls if u))
    return network_urls[0] if len(network_urls) == 1 else ""


def click_play(driver):
    # Avoid iframe traversal: this previously caused renderer hangs on some headless runs.
    try:
        outcome = driver.execute_script("""
            const videos = Array.from(document.querySelectorAll('video'));
            let attempted = 0;
            for (const v of videos) {
              try { v.muted = true; v.playsInline = true;
                    const promise = v.play();
                    if (promise && promise.catch) promise.catch(() => {});
                    attempted++; } catch(e) {}
            }
            return {count: videos.length, attempted};
        """)
        LOG.info("HTML5 Play attempt: %s", outcome)
        if outcome and outcome.get("attempted"):
            return True
    except WebDriverException as exc:
        LOG.warning("HTML5 player activation failed: %s", str(exc)[:160])
    # Fallback to visibly identifiable player control in the main document only.
    try:
        return bool(driver.execute_script("""
            const selectors = [
              '.vjs-big-play-button', '.plyr__control--overlaid',
              '.jw-icon-display', '[aria-label="Play"]',
              'button[title="Play"]'
            ];
            for (const sel of selectors) {
              const el = document.querySelector(sel);
              if (el && el.getClientRects().length) { el.click(); return true; }
            }
            return false;
        """))
    except WebDriverException:
        return False


def extract_video_links(driver, listing, cfg):
    """Collect listing links while progressively scrolling lazy-loaded pages.

    A single jump to document.body.scrollHeight can miss cards that are only
    inserted as intermediate scroll positions are reached. Keep scrolling in
    viewport-sized steps until the page is at the bottom and the number of
    discovered video links has remained stable for several rounds, subject to
    a hard max_scrolls safety cap.
    """
    safe_page(driver, listing)
    time.sleep(float(cfg.get("page_wait_seconds", 2)))
    src = driver.page_source
    if is_challenge(src) or is_challenge(driver.title):
        raise RuntimeError(f"Security challenge at {listing}; no bypass attempted")

    links = {}
    max_scrolls = max(0, int(cfg.get("max_scrolls", 100)))
    stable_limit = max(1, int(cfg.get("stable_scroll_rounds", 5)))
    scroll_wait = max(0.2, float(cfg.get("scroll_wait_seconds", 1.5)))
    stable_rounds = 0

    def collect_visible_links():
        before = len(links)
        soup = BeautifulSoup(driver.page_source, "html.parser")
        for a in soup.select("a[href]"):
            canonical = canonical_video_url(a.get("href", ""), listing)
            if not canonical:
                continue
            img = a.find("img")
            title = (a.get("title") or (img.get("alt") if img else "")
                     or a.get_text(" ", strip=True))
            thumb = ""
            if img:
                thumb = (img.get("data-src") or img.get("data-original")
                         or img.get("src") or "")
            links.setdefault(canonical, {
                "title": title.strip(),
                "thumbnail": urljoin(listing, thumb) if thumb else ""
            })
        return len(links) - before

    collect_visible_links()
    for index in range(max_scrolls):
        added = driver.execute_script("""
            const oldY = window.scrollY;
            const step = Math.max(Math.floor(window.innerHeight * 0.8), 500);
            window.scrollBy(0, step);
            return {oldY, newY: window.scrollY,
                    atBottom: window.innerHeight + window.scrollY >=
                              document.documentElement.scrollHeight - 4};
        """) or {}
        time.sleep(scroll_wait)
        new_links = collect_visible_links()
        if new_links:
            stable_rounds = 0
        else:
            stable_rounds += 1
        at_bottom = bool(added.get("atBottom"))
        LOG.info("Listing scroll %d/%d: %d video links (+%d), bottom=%s, stable=%d/%d",
                 index + 1, max_scrolls, len(links), new_links, at_bottom,
                 stable_rounds, stable_limit)
        if at_bottom and stable_rounds >= stable_limit:
            break

    if max_scrolls and index + 1 >= max_scrolls:
        LOG.warning("Reached max_scrolls=%d for %s; listing may contain more items",
                    max_scrolls, listing)
    return links


def select_media(found):
    # Keep the observed URL, including all signed query parameters.
    # Prefer 1080/high resolution if clearly labelled, otherwise first observed.
    return sorted(found, key=lambda u: (
        1080 if "1080" in u.lower() else
        720 if "720" in u.lower() else
        480 if "480" in u.lower() else 0
    ), reverse=True)[0] if found else ""


def scrape_video(driver, url, fallback, cfg, category):
    network_mp4_urls(driver, cfg)  # discard any prior page's logs
    safe_page(driver, url)
    time.sleep(float(cfg.get("page_wait_seconds", 2)))
    if is_challenge(driver.title) or is_challenge(driver.page_source):
        LOG.warning("Security challenge on video page: %s", url)
        return None
    soup = BeautifulSoup(driver.page_source, "html.parser")
    title_meta = soup.select_one('meta[property="og:title"]')
    image_meta = soup.select_one('meta[property="og:image"]')
    title = (title_meta.get("content", "") if title_meta else "") or fallback.get("title") or driver.title
    thumb = (image_meta.get("content", "") if image_meta else "") or fallback.get("thumbnail", "")
    play = click_play(driver)
    LOG.info("Player activation attempted=%s for %s", play, url)
    network_found = []
    player_found = []
    selected = ""
    for s in range(int(cfg.get("video_wait_seconds", 10)) + 1):
        for u in network_mp4_urls(driver, cfg):
            if u not in network_found:
                network_found.append(u)
        player_found = page_mp4_urls(driver, cfg)
        selected = choose_page_media(player_found, network_found)
        if selected:
            LOG.info("Unambiguous player MP4 identified after %d second(s)", s)
            break
        time.sleep(1)
    LOG.info("Player MP4 URLs=%d; page network MP4 URLs=%d",
             len(player_found), len(network_found))
    if selected:
        LOG.info("Captured actual playing-page MP4 host=%s url=%s", urlparse(selected).hostname, selected)
    if not selected:
        return None
    return {
        "category": category,
        "title": BeautifulSoup(title, "html.parser").get_text(" ", strip=True),
        "page_url": url,
        "stream_url": selected,
        "thumbnail": thumb,
        "qualities": {"Auto": selected},
        "scraped_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")
    }


def resolve_output_path(configured):
    """Write relative outputs alongside this script, independent of shell CWD."""
    raw = str(configured or "super_playlist.json").strip()
    if not raw or any(ord(ch) < 32 for ch in raw):
        raise ValueError(f"Invalid output_json filename: {raw!r}")
    out = Path(raw).expanduser()
    if not out.is_absolute():
        out = Path(__file__).resolve().parent / out
    if out.suffix.lower() != ".json":
        raise ValueError(f"output_json must end in .json: {str(out)!r}")
    return out


def atomic_json_write(filename, data):
    """Write JSON safely and atomically; always clean temporary file on error."""
    p = Path(filename)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", suffix=".tmp",
            prefix=p.stem + "-", dir=str(p.parent), delete=False
        ) as fh:
            tmp_name = fh.name
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_name, p)
    except OSError:
        LOG.exception("JSON write failed: destination=%r parent_exists=%s",
                      str(p), p.parent.is_dir())
        raise
    finally:
        if tmp_name:
            try:
                Path(tmp_name).unlink(missing_ok=True)
            except OSError:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="super_config.json")
    ap.add_argument("--discover-only", action="store_true",
                    help="Only collect video-page links; do not open video pages or inspect media")
    args = ap.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    out = resolve_output_path(cfg.get("output_json", "super_playlist.json"))
    failed_out = out.with_name("super_failed.json")
    summary_out = out.with_name("super_summary.json")
    LOG.info("Playlist output path: %s", out)

    # No arbitrary 25-video limit: process all configured pages. Only media-confirmed
    # entries enter the main playlist; unsuccessful pages are recorded separately.
    seen = set()
    stream_owners = {}
    records = []
    failed = []
    page_stats = []
    discovered_records = []
    driver = None
    attempts = 0
    try:
        driver = make_driver(cfg)
        for group in cfg.get("categories", []):
            category = group.get("slug", "search")
            for listing in group.get("urls", []):
                LOG.info("Category %s listing: %s", category, listing)
                stat = {"category": category, "listing_url": listing,
                        "discovered": 0, "unique_attempted": 0,
                        "duplicates_skipped": 0, "mp4_found": 0,
                        "no_mp4": 0, "errors": 0}
                page_stats.append(stat)
                try:
                    discovered = extract_video_links(driver, listing, cfg)
                except (WebDriverException, RuntimeError) as exc:
                    LOG.error("Listing failed: %s", exc)
                    stat["error"] = str(exc)[:250]
                    continue
                stat["discovered"] = len(discovered)
                LOG.info("Found %d video pages", len(discovered))
                for page_url, details in discovered.items():
                    discovered_records.append({
                        "category": category,
                        "listing_url": listing,
                        "page_url": page_url,
                        "title": details.get("title", ""),
                        "thumbnail": details.get("thumbnail", "")
                    })
                if args.discover_only:
                    LOG.info("Discover-only: skipping media extraction for %s", listing)
                    continue
                items = list(discovered.items())
                limit = int(cfg.get("max_videos_per_listing", 0))
                if limit > 0:
                    items = items[:limit]
                for i, (url, fallback) in enumerate(items, 1):
                    if url in seen:
                        stat["duplicates_skipped"] += 1
                        continue
                    seen.add(url)
                    stat["unique_attempted"] += 1
                    attempts += 1
                    try:
                        item = scrape_video(driver, url, fallback, cfg, category)
                        if item:
                            stream = item["stream_url"]
                            owner = stream_owners.get(stream)
                            if not claim_stream_url(stream_owners, stream, url):
                                # Never silently assign one stream to two
                                # distinct video pages. Record it for review.
                                stat["no_mp4"] += 1
                                failed.append({
                                    "category": category, "page_url": url,
                                    "listing_url": listing,
                                    "reason": "stream_url_collision",
                                    "detail": f"Stream already assigned to {owner}"
                                })
                                LOG.error("Rejecting stream collision: %s (already assigned to %s)",
                                          url, owner)
                            else:
                                records.append(item)
                                stat["mp4_found"] += 1
                                atomic_json_write(out, records)
                        else:
                            stat["no_mp4"] += 1
                            failed.append({"category": category, "page_url": url,
                                           "listing_url": listing, "reason": "no_matching_mp4"})
                        LOG.info("Video %d/%d: stream=%s", i, len(items), bool(item))
                    except (TimeoutException, WebDriverException) as exc:
                        stat["errors"] += 1
                        failed.append({"category": category, "page_url": url,
                                       "listing_url": listing, "reason": "browser_error",
                                       "detail": str(exc)[:250]})
                        LOG.error("Browser problem for video %s: %s", url, str(exc)[:160])
                        try:
                            driver.quit()
                        except Exception:
                            pass
                        driver = make_driver(cfg)
                    except Exception as exc:
                        stat["errors"] += 1
                        failed.append({"category": category, "page_url": url,
                                       "listing_url": listing, "reason": "exception",
                                       "detail": str(exc)[:250]})
                        LOG.exception("Video failed: %s", url)
                LOG.info("LISTING SUMMARY: %s discovered=%d new=%d duplicate=%d mp4=%d no_mp4=%d errors=%d",
                         listing, stat["discovered"], stat["unique_attempted"],
                         stat["duplicates_skipped"], stat["mp4_found"],
                         stat["no_mp4"], stat["errors"])
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
        summary = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": "discover_only" if args.discover_only else "full_scrape",
            "listing_pages": len(page_stats),
            "total_links_discovered_including_duplicates": sum(x["discovered"] for x in page_stats),
            "unique_video_pages_attempted": attempts,
            "duplicate_video_links_skipped": sum(x["duplicates_skipped"] for x in page_stats),
            "videos_with_matching_mp4": len(records),
            "discovered_video_page_records": len(discovered_records),
            "unique_discovered_video_pages": len({x["page_url"] for x in discovered_records}),
            "unresolved_videos": len(failed),
            "per_listing": page_stats,
        }
        atomic_json_write(summary_out, summary)
        atomic_json_write(failed_out, failed)
        if args.discover_only:
            atomic_json_write(out.with_name("super_discovered.json"), discovered_records)
        LOG.info("FINAL COUNTS: listed=%d unique_attempted=%d mp4_found=%d unresolved=%d",
                 summary["total_links_discovered_including_duplicates"],
                 attempts, len(records), len(failed))
        LOG.info("Reports: %s and %s", summary_out, failed_out)
    if args.discover_only:
        LOG.info("Discovery complete: %d unique video pages; see super_discovered.json",
                 summary["unique_discovered_video_pages"])
    elif records:
        LOG.info("Saved %d video entries to %s", len(records), out)
    else:
        LOG.error("No matching MP4 streams; existing playlist preserved")
        raise SystemExit(1)


if __name__ == "__main__":
    main()

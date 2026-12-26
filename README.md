# Video listing scraper — corrected build

This build fixes a confirmed listing-link bug: the previous URL matcher accepted only `/video/<slug>` and rejected localized video-page paths such as `/es/video/<slug>`. The supplied saved HTML sources for `/hentai/2` and `/hentai/2`'s later-page sample each contain 24 distinct `/es/video/...` links; the old matcher rejected those paths, explaining why the scraper reported zero on some listing pages.

## Important scope

Use this only where automated access and reuse are authorized. The scraper does not bypass security challenges, logins, paywalls, or other access controls, and it does not invent signed media URLs. If the site blocks automation, stop and use its permitted access method.

## Windows CMD / PowerShell

1. Install Python 3.11+ and Google Chrome.
2. Extract the ZIP.
3. Open CMD/PowerShell in the extracted folder.
4. Install dependencies:

   ```cmd
   py -3.11 -m pip install -r requirements.txt
   ```

5. First run discovery-only mode. This checks listing pages and writes `super_discovered.json` without opening individual video pages:

   ```cmd
   py -3.11 super_scraper.py --config super_config.json --discover-only
   ```

6. Check `super_summary.json` and `super_discovered.json`. Confirm the per-listing counts look reasonable before full scraping.
7. If discovery is correct, run the full metadata/media-source pass:

   ```cmd
   py -3.11 super_scraper.py --config super_config.json
   ```

The configured `max_videos_per_listing: 0` means no artificial per-listing cap. Duplicate video-page URLs are skipped across configured listings. Some listings can overlap, so the total unique count may be less than 9 × 24.

## Outputs

- `super_discovered.json`: discovery-only output with listing URL, video page URL, title and thumbnail.
- `super_playlist.json`: entries for which the player yielded an unambiguous permitted MP4 URL.
- `super_failed.json`: unresolved pages and reasons.
- `super_summary.json`: per-listing discovered, duplicate, successful and failed counts.

`stream_url` is a temporary/signed player URL when the site supplies one; it may expire. The scraper does not download the video file.

## Tests

```cmd
py -3.11 -m unittest discover -s tests -v
```

The GitHub Actions workflow is in `.github/workflows/super_scrape.yml` and runs tests before the scheduled/manual scrape.

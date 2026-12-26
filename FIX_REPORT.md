# Fix report

## Confirmed root cause

The uploaded scraper used `^/video/[^/?#]+/?$`. The supplied saved listing HTML contains localized links such as `/es/video/<slug>`. These paths do not match the old regular expression, so valid cards were discarded before processing. Inspection of the two supplied saved HTML files found 24 distinct video-page URLs in each, and those examples use the localized `/es/video/` path.

## Changes

- Accept `/video/<slug>` and localized forms such as `/es/video/<slug>`, `/br/video/<slug>`, and `/pt-br/video/<slug>`.
- Keep canonical page URLs distinct by locale and slug.
- Preserve the configured nine listing URLs and unlimited per-listing cap (`0`).
- Add `--discover-only` so the user can verify listing counts before spending time resolving player streams.
- Add regression tests for locale URL matching and rejecting unrelated paths/hosts.
- Put the GitHub Actions workflow in the required `.github/workflows/` directory and run tests before scraping.

## Verification

- The updated URL matcher was checked against the supplied `page2.html` and `page22.html`: 24 unique video links were accepted from each saved source.
- Unit tests cover English, Spanish, Brazilian Portuguese, Dutch, French, Italian, German, region-prefixed locale paths, and invalid paths/hosts.
- Python compilation and JSON/YAML syntax checks are run during packaging.

## Limits

No live scrape was run in this environment. The exact count depends on what each configured page returns to the user's browser session, whether content is lazy-loaded, and whether access is permitted. Discovery-only mode is the recommended first test. Not every discovered page is guaranteed to expose a directly observable MP4 URL.

# Procurement Market Briefs: portfolio video script

- Video: `procurement-market-briefs-portfolio.mp4` (67.6 s, 1920x1080, 30 fps, H.264 + AAC, `+faststart`)
- Subtitles: `procurement-market-briefs-portfolio.en.srt`, `.en.vtt` (also burned in)
- Thumbnail: `procurement-market-briefs-portfolio-thumbnail.png` (1920x1080)
- Audience: international recruiters and hiring managers
- Angle: automated reporting (data sources, pipeline, generated briefs)
- Narration: ElevenLabs voice "Stephany's clone", `eleven_multilingual_v2`, one take per scene, speed 1.12
- Pinned editions: 2026-11-21 (shown) and 2026-10-29 (shown for comparison). Later monthly
  editions do not change the video.

## Data, in plain terms

- **Public:** the Aerospace Supply Market Brief and the Brazil EV Supply Chain Brief use only
  official data: Banco Central do Brasil SGS (PTAX USD series 1, EUR series 21619, IPCA 433),
  U.S. BLS producer price indexes (PCU334511 avionics, PCU336413 aircraft parts, PCU336412
  engines) and MDIC Comex Stat imports by NCM (8807, 8411, 8703, 8708, 8507).
- **Synthetic:** the Monthly Procurement Performance Report (fictitious aerospace buyer) and the
  supplier quality, Six Sigma and non-conformance reports (fictitious EV plant). Each page says
  so in its footer; the procurement report also carries a "Synthetic data · portfolio case" chip.
- **Automated:** download, synthetic month extension, every figure, chart and sentence, A4
  rendering, PDF/HTML/PNG export and the commit of the edition (GitHub Actions, 16th of each month).
- **Not automated:** the EV import duty schedule (coded from Gecex decisions as reported by the
  trade press) and the optional human-written note in `config/context.json` on the event behind
  an FX move.
- **Not claimed:** realized savings or business impact. The synthetic reports show the method.

## Narration and evidence

| # | Scene | Narration | Source of each statement |
|---|---|---|---|
| 01 | Problem | Market data for sourcing is scattered across agencies and goes stale fast. | Framing; the pipeline reads three agencies' APIs (`pipeline/fetch_public.py`). |
| 02 | Problem | Procurement Market Briefs turns it into one-page briefs, rebuilt monthly in English and Portuguese. | `README.md` (intro); `editions/2026-11-21/manifest.json` has `en` and `pt`, six briefs each. |
| 03 | Sources | Three public sources feed it: central bank exchange rates, U.S. producer prices and Brazilian imports. | `data/public/sources_status.json` keys `bcb`, `bls`, `comex`; series codes in `pipeline/fetch_public.py`. |
| 04 | Pipeline | Each month, GitHub Actions runs the tests, fetches the data and commits a new edition. | `.github/workflows/monthly-briefs.yml`: cron `23 11 16 * *`, `pytest` before `run_edition.py`, `git commit -m "Edition …"`. On screen, "last scheduled run 16 Nov 2026, success, 6 min" is from the GitHub Actions run history (`gh run list`, run 43867775057). |
| 05 | Pipeline | When a source is late, the page says so. | `briefs/vintage.py` writes the "Partial coverage: …" source line; the quoted example is from `README.md` (Data vintage). |
| 06 | Brief | Every number and headline is computed from the data. | `README.md` (How it works, step 3). On screen, 29 Oct vs 21 Nov values from the two manifests: +11.1% → +11.5%, +17.2% → +22.6%, PTAX 5.3420 → 5.6518. |
| 07 | Brief | The November edition shows aircraft parts imports up 11.5%, and U.S. avionics producer prices up 22.6%. | Manifest 2026-11-21 (`g` 11.55, `avionics_ppi` 22.62). Recomputed: NCM 8807 FOB Jan–Oct 2026 USD 1,606.7 M vs 2025 USD 1,440.4 M = +11.5% (`comex_aero_8807_8411.csv`); PCU334511 Oct 2026 267.890 vs Oct 2025 = +22.6% (`bls_ppi_aeroespacial_metais_mensal.csv`). |
| 08 | Findings | The actions follow: index-linked avionics renewals, and a fresh look at currency assumptions. | Aerospace brief 2026-11-21, "Implications for procurement" items 1 and 2 (index-linked clauses with PPI PCU334511; "the planning assumption of a stronger BRL no longer holds"). |
| 09 | Findings | The EV brief shows electrified car imports up 165%, 93% from China. | Manifest 2026-11-21 (`growth` 164.9, `units` 476,285, `china` 92.7). Recomputed from `comex_auto_8703_8708_8507.csv`, NCM 8703.40/50/60/70/80, Jan–Oct: 476,285 vs 179,787 units = +165%; China 92.7%. |
| 10 | Synthetic | Four companion reports run on labeled synthetic data, so their figures show the method, not real results. | Footers of the four synthetic reports in `editions/2026-11-21/en/*.html`; `README.md` (Limitations). |
| 11 | Close | Procurement Market Briefs. Signal and Structure. | Project name and brand (`README.md`, About). |

Other on-screen figures: "12 PDFs per edition" (six briefs × two languages, `README.md`);
"16th, 11:23 UTC" (workflow cron); "five editions" up to 2026-11-21 (`editions/`).

The build stops if any of these no longer holds: `check_narration` in
`source/build_video.py` runs 16 checks against the manifests, the public data files, the
workflow and `briefs/vintage.py`.

## Visual sources

All panels show committed outputs, unchanged: the English PNG pages of editions 2026-11-21
(all six) and 2026-10-29 (aerospace). Pipeline and source cards are drawn from the repository's
own documentation. Monogram: `source/assets/sa-monogram-1024.png` (official SA C2 file, same
copy as in the other portfolio videos).

# Report and slides

| Path | What it is |
|---|---|
| `Campus_SDN_Report.docx` | The project report (18 pages, A4). Fill in the names on the cover page. |
| `Campus_SDN_Report.pdf` | The same report as a PDF, for a quick look. Re-export it from Word after editing the cover. |
| `figures/` | Every picture used in the report: dashboard screenshots, the architecture and new-flow diagrams (with their HTML sources), and the result plots copied from `results/`. |
| `slides/` | Source files of the slide deck (16 slides with speaker notes). |
| `source/` | The script that builds the Word report. |

## Slides

The deck itself lives online as a Claude artifact:
https://claude.ai/artifact/U4pytvxeZXZpL7J5iGPNRc

It is private to your account. To get a file, open the link and download it as PowerPoint (.pptx) or PDF.
The files in `slides/` are a backup of its content: `deck.json` (slide order and fonts), `deck.css` (shared
look) and one HTML file per slide, with the speaker notes in each slide's `<aside>`.

## Rebuilding the Word report

Only needed if you change the text in `source/report.js`. It needs Node.js:

```bash
cd report/source
npm install        # or: corepack pnpm install
node report.js     # writes ../Campus_SDN_Report.docx
```

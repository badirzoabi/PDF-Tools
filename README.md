# PDF Tools

A small Windows desktop app (Python + Qt) for everyday PDF work. Drag PDF files or folders from Explorer into any tab.

| Tab | What it does |
|---|---|
| **Organize pages** | Drop several PDFs, see every page as a color-coded thumbnail, drag pages into any order (across files), rotate / duplicate / delete / reverse, double-click to preview, then save as one PDF. |
| **Merge files** | Combine whole PDFs in the order you arrange them. |
| **Compress** | Light (lossless), Medium (150 dpi images) or Strong (96 dpi). Shows before/after size; never makes a file bigger. |
| **Rename** | Edit names directly or batch-rename with find/replace, prefix/suffix, numbering, case and spaces→underscores, with live preview. |

## Install & run

```
pip install -r requirements.txt
python pdf_tools.py            # or: pythonw pdf_tools.py  (no console window)
python pdf_tools.py a.pdf b.pdf  # opens files straight in the page organizer
```

To create a desktop shortcut, point it at `pythonw.exe "path\to\pdf_tools.py"` and use `pdf_tools.ico` as its icon
(regenerate the icon with `python pdf_tools.py --make-icon pdf_tools.ico`).

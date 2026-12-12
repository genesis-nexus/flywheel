"""Extract review candidates from uploaded evidence without executing embedded content."""
import csv
import hashlib
import io
import subprocess
import tempfile
import zipfile
from pathlib import Path
from .providers import item

MAX_BYTES = 8 * 1024 * 1024


def extract(name, data, options, series):
    if not data or len(data)>MAX_BYTES:
        raise ValueError("Choose a file of up to 8 MiB")
    file_id = hashlib.sha256(data).hexdigest()
    ext = Path(name).suffix.lower()
    stream = io.BytesIO(data)
    output = []

    def add(location, title, body, key=None, evidence=None):
        ref = {"filename":name,"location":location,"file_id":file_id,**(evidence or {})}
        output.append(item(key or f"file:{file_id}:{location}", title, body, True, location, file_id, ref))
        if len(output)>2000:
            raise ValueError("Split this file into fewer than 2,001 items")

    if ext in (".xlsx",".docx"):
        with zipfile.ZipFile(stream) as z:
            if sum(x.file_size for x in z.infolist())>64*1024*1024:
                raise ValueError("Expanded file exceeds 64 MiB")
        stream.seek(0)
    if ext in (".xlsx",".csv",".xls"):
        sheet = options.get("sheet") or ""
        if ext==".xlsx":
            import openpyxl
            book = openpyxl.load_workbook(stream,read_only=True,data_only=True)
            ws = book[sheet] if sheet else book.active
            sheet, rows = ws.title, ws.values
        elif ext==".xls":
            import xlrd
            book = xlrd.open_workbook(file_contents=data,on_demand=True)
            ws = book.sheet_by_name(sheet) if sheet else book.sheet_by_index(0)
            sheet, rows = ws.name, (ws.row_values(i) for i in range(ws.nrows))
        else:
            rows = csv.reader(io.StringIO(data.decode("utf-8-sig")))
        rows = iter(rows)
        headers = [str(x or "").strip() for x in next(rows,())]
        names = [options.get(k) or d for k,d in (("key","ID"),("title","Title"),("criteria","Criteria"))]
        if any(headers.count(k)!=1 for k in names):
            raise ValueError("Select unique key, title and criteria column names from the header row")
        indices = [headers.index(k) for k in names]
        seen = set()
        for i,row in enumerate(rows,2):
            if not any(x is not None and x!="" for x in row):
                continue
            key,title,body = [str(row[k]) if k<len(row) and row[k] is not None else "" for k in indices]
            if not key.strip() or key in seen:
                raise ValueError(f"Missing or duplicate row key at row {i}")
            seen.add(key)
            add(f"{sheet or 'Table'} · row {i}",title,body,f"row:{series}:{sheet}:{key}")
    elif ext==".docx":
        from docx import Document
        heading, parts = name, []
        for p in Document(stream).paragraphs:
            if p.style and p.style.name.startswith("Heading"):
                if parts:
                    add(f"Section {len(output)+1}",heading,"\n".join(parts))
                heading, parts = p.text, []
            elif p.text.strip():
                parts.append(p.text)
        if parts:
            add(f"Section {len(output)+1}",heading,"\n".join(parts))
    elif ext==".doc":
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"document.doc"
            path.write_bytes(data)
            try:
                result = subprocess.run(["antiword", str(path)], capture_output=True, timeout=30, check=True)
            except (FileNotFoundError,subprocess.SubprocessError):
                raise ValueError("Install antiword for legacy DOC files or save as DOCX") from None
            add("Document",name,result.stdout.decode("utf-8",errors="replace"))
    elif ext==".pdf":
        import fitz
        with fitz.open(stream=data,filetype="pdf") as doc:
            for i,page in enumerate(doc,1):
                add(f"Page {i}",f"{name} · page {i}",page.get_text().strip())
    elif ext in (".png",".jpg",".jpeg",".webp",".tif",".tiff"):
        from PIL import Image
        with Image.open(stream) as img:
            if img.width*img.height>24_000_000:
                raise ValueError("Image exceeds 24 megapixels")
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)/"image.png"
                img.convert("RGB").save(path)
                try:
                    r = subprocess.run(["tesseract",str(path),"stdout","tsv"],capture_output=True,timeout=30,check=True)
                    words = [{"text":w["text"],"box":[int(w[k]) for k in ("left","top","width","height")]}
                             for w in csv.DictReader(io.StringIO(r.stdout.decode()),delimiter="\t") if w["text"].strip()]
                except (FileNotFoundError,subprocess.SubprocessError):
                    words = []
            add("Image",name," ".join(w["text"] for w in words),evidence={"regions":words})
    elif ext in (".txt",".md"):
        add("Document",name,data.decode("utf-8-sig"))
    else:
        raise ValueError("Use XLSX, XLS, CSV, DOCX, PDF, text, or a raster image of the diagram")
    if not output:
        add("Document",name,"")
    return file_id,output

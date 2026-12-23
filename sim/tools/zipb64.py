import sys, zipfile, base64, io, pathlib
d = pathlib.Path(sys.argv[1]); buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for f in ("scenario.yaml", "sealed.yaml", "rubric.yaml"):
        z.write(d / f, f)
print(base64.b64encode(buf.getvalue()).decode())

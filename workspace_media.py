"""Local PDF and image inspection. The optional readers run outside the Git hook process."""
import io
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import warnings
from xml.parsers import expat


IMAGES = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP",
          ".tif": "TIFF", ".tiff": "TIFF", ".gif": "GIF", ".bmp": "BMP"}
LABELS = {"PDF", "图片"}
AREAS = {"文件结构", "PDF 正文", "PDF 属性", "PDF 批注", "PDF 链接", "PDF 表单或书签",
         "PDF 图片", "PDF 附件或脚本", "图片像素", "EXIF 信息", "GPS 定位", "图片属性", "PNG 文本"}
LOCATION = re.compile(r"(?:第 [1-9][0-9]{0,2} 页)?")
IDENTITY = "媒体身份字段待复核"
GPS = "图片含 GPS 定位元数据"
PIXELS = "图像内容未核验"
ACTIVE = "PDF 含附件、脚本或交互内容"
LOCKED = "PDF 已加密"
UNKNOWN = "文件损坏或存在未核验内容"
LIMIT = "媒体解析超限或超时"
MISSING = "缺少本地解析组件"
ADVICE = {
    IDENTITY: "请在发布副本核对作者、署名和设备标识。",
    GPS: "请在发布副本移除定位元数据后复查。",
    PIXELS: "未对像素执行识别。请核对图中隐私，另备可核验的发布版本。",
    ACTIVE: "请单独核对附件、脚本及交互内容，另备静态发布副本。",
    LOCKED: "请在本机核对原件并另备可读取的脱敏副本。",
    UNKNOWN: "请核对格式和完整性，另存不含历史增量或复杂内容的副本后复查。",
    LIMIT: "请拆分文件或精简发布副本后复查。",
    MISSING: "请核对当前 Python 的系统安装。PDF 需要 pypdf，图片需要 Pillow。",
}
MAX_FINDINGS = 10
MAX_BYTES = 8 * 1024 * 1024
MAX_TEXT = 1024 * 1024
MAX_ITEMS = 10000
MAX_PAGES = 200
TIMEOUT = 12


def suffix(name):
    ext = Path(name).suffix.lower()
    return ext if ext == ".pdf" or ext in IMAGES else ""


class Fields:
    """Keep values in an anonymous pipe only. No file writing or diagnostics from content."""
    def __init__(self):
        self.items = []
        self.remaining = MAX_TEXT

    def add(self, area, page=0, *, risk="", text=""):
        if not risk and not text.strip():
            return
        self.remaining -= len(text)
        if self.remaining < 0 or len(self.items) >= MAX_ITEMS:
            raise OverflowError()
        self.items.append((risk, area, f"第 {page} 页" if page else "", text))

    def metadata(self, area, name, value):
        key = name.lower()
        self.add(area, text=name + "=" + value)
        if value.strip() and (key in ("author", "artist", "creator", "copyright", "owner", "xp author")
                              or key.endswith(("serialnumber", "ownername"))):
            self.add(area, risk=IDENTITY)
        if key.startswith("gps") or key in ("latitude", "longitude"):
            self.add("GPS 定位", risk=GPS)


def xmp(raw, out, area):
    """Inspect XML values without custom entities. Preserve nested author containers."""
    if len(raw) > MAX_TEXT:
        raise OverflowError()
    stack = []

    def reject(*_):
        raise ValueError()

    def start(tag, attrs):
        if len(stack) > 60:
            raise OverflowError()
        name = tag.rpartition("}")[2]
        stack.append((name, []))
        for k, v in attrs.items():
            out.metadata(area, k.rpartition("}")[2], v)

    def end(_):
        key, chunks = stack.pop()
        text = "".join(chunks).strip()
        if text:
            if any(k.casefold() in ("creator", "author") for k, _ in stack):
                out.add(area, risk=IDENTITY)
            out.metadata(area, key, text)

    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartDoctypeDeclHandler = parser.ExternalEntityRefHandler = reject
    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler = lambda s: stack and stack[-1][1].append(s)
    parser.CommentHandler = lambda s: out.add(area, text=s)
    parser.Parse(raw, True)


def read_image(raw, ext, out):
    from PIL import Image, ExifTags, PngImagePlugin
    Image.MAX_IMAGE_PIXELS = 40_000_000
    PngImagePlugin.MAX_TEXT_MEMORY = MAX_TEXT
    PngImagePlugin.MAX_TEXT_CHUNK = MAX_TEXT
    expected = IMAGES[ext]
    with Image.open(io.BytesIO(raw), formats=[expected]) as img:
        if img.width * img.height > Image.MAX_IMAGE_PIXELS:
            raise OverflowError()
        out.add("图片像素", risk=PIXELS)
        tags = img.getexif()
        fields = list(tags.items())
        if 34665 in tags:
            fields += list(tags.get_ifd(34665).items())
        if len(fields) > MAX_ITEMS:
            raise OverflowError()
        for key, value in fields:
            if key == 700 and isinstance(value, bytes):
                xmp(value, out, "图片属性")
                continue
            if key == 34853:
                out.add("GPS 定位", risk=GPS)
                continue
            if isinstance(value, bytes):
                if 40091 <= key <= 40095:
                    value = value.decode("utf-16-le", "replace")
                elif value.startswith(b"UNICODE\0"):
                    value = value[8:].decode("utf-16", "replace")
                else:
                    value = value.removeprefix(b"ASCII\0\0\0").decode("utf8", "replace")
            if isinstance(value, str):
                name = "Author" if key == 40093 else ExifTags.TAGS.get(key, "EXIF")
                out.metadata("EXIF 信息", name, value.strip("\0"))
        # PNG may place tEXt/iTXt after IDAT. Pillow's text property also reads those.
        if expected == "PNG":
            for key, value in img.text.items():
                out.metadata("PNG 文本", key, value)
        for key, value in img.info.items():
            if key in ("xmp", "XML:com.adobe.xmp"):
                xmp(value, out, "图片属性")
            elif key == "comment" and isinstance(value, bytes):
                out.add("图片属性", text=value.decode("utf8", "replace"))
            elif expected != "PNG" and isinstance(value, str):
                out.metadata("图片属性", key, value)


def read_pdf(raw, out):
    from pypdf import PdfReader, filters
    from pypdf.generic import ByteStringObject, NameObject, TextStringObject
    if not raw.startswith(b"%PDF-") or not raw.rstrip().endswith(b"%%EOF"):
        raise ValueError()
    if raw.count(b"%%EOF") != 1:
        out.add("文件结构", risk=UNKNOWN)
    import pypdf
    if hasattr(pypdf, "Configuration"):
        for key in ("zlib_maximum_output_length", "lzw_maximum_output_length", "run_length_maximum_output_length",
                    "array_based_stream_maximum_output_length", "maximum_declared_stream_length"):
            if hasattr(pypdf.Configuration, key):
                setattr(pypdf.Configuration, key, MAX_BYTES)
    elif hasattr(filters, "ZLIB_MAX_OUTPUT_LENGTH"):
        filters.ZLIB_MAX_OUTPUT_LENGTH = MAX_BYTES
    doc = PdfReader(io.BytesIO(raw), strict=True)
    if doc.is_encrypted:
        out.add("文件结构", risk=LOCKED)
        return
    if sum(map(len, doc.xref.values())) > MAX_ITEMS or len(doc.pages) > MAX_PAGES:
        raise OverflowError()
    if not doc.pages:
        out.add("PDF 正文", risk=UNKNOWN)
    visited = set()
    budget = MAX_ITEMS * 5

    def walk(obj, area, page=0, depth=0):
        nonlocal budget
        budget -= 1
        if budget < 0 or depth > 60:
            raise OverflowError()
        item = obj.get_object() if hasattr(obj, "get_object") else obj
        if isinstance(item, TextStringObject):
            out.add(area, page, text=str(item))
        elif isinstance(item, ByteStringObject):
            out.add(area, page, risk=UNKNOWN)
        elif isinstance(item, (dict, list)):
            if id(item) in visited:
                return
            visited.add(id(item))
            if isinstance(item, list):
                for child in item:
                    walk(child, area, page, depth + 1)
                return
            if item.get("/Subtype") == "/Image":
                out.add("PDF 图片", page, risk=PIXELS)
            if item.get("/Type") == "/EmbeddedFile" or any(
                    k in item for k in ("/EmbeddedFiles", "/EF", "/JS", "/JavaScript", "/XFA", "/RichMediaContent")
            ) or item.get("/S") in ("/Launch", "/GoToR", "/SubmitForm", "/ImportData", "/JavaScript"):
                out.add("PDF 附件或脚本", page, risk=ACTIVE)
            if item.get("/Type") == "/Metadata" and hasattr(item, "get_data"):
                xmp(item.get_data(), out, "PDF 属性")
            for key, child in item.items():
                if key in ("/Parent", "/P", "/Pages", "/Kids", "/Prev", "/Next") and area != "PDF 表单或书签":
                    continue
                place = "PDF 链接" if key == "/URI" else "PDF 批注" if key == "/Annots" else area
                if key == "/Author" or (key == "/T" and area == "PDF 批注"):
                    if str(item.get(key, "")).strip():
                        out.add(place, page, risk=IDENTITY)
                if isinstance(child, (TextStringObject, NameObject)) and place == "PDF 属性":
                    out.add(place, page, text=str(key)[1:] + "=" + str(child))
                walk(child, place, page, depth + 1)

    if "/Info" in doc.trailer:
        walk(doc.trailer["/Info"], "PDF 属性")
    for number, page in enumerate(doc.pages, 1):
        walk(page, "PDF 正文", number)
        text = page.extract_text()
        out.add("PDF 正文", number, text=text)
        if "\ufffd" in text or not text.strip():
            out.add("PDF 正文", number, risk=UNKNOWN)
        contents = page.get_contents()
        if contents is not None:
            for _, op in contents.operations:
                if op == b"INLINE IMAGE":
                    out.add("PDF 图片", number, risk=PIXELS)
    walk(doc.trailer["/Root"], "PDF 表单或书签")
    # A page reader can silently ignore stale objects even in non-incremental exports.
    if any((generation, n) not in doc.resolved_objects for generation, table in doc.xref.items() for n in table):
        out.add("文件结构", risk=UNKNOWN)


def worker_budget():
    """Apply a process-local ceiling before loading a parser or decoding any streams."""
    bound = 384 * 1024 * 1024
    if sys.platform.startswith("linux"):
        import resource
        _, current = resource.getrlimit(resource.RLIMIT_AS)
        if current != resource.RLIM_INFINITY:
            bound = min(current, bound)
        resource.setrlimit(resource.RLIMIT_AS, (bound, bound))
    elif os.name == "nt":
        import ctypes as c
        from ctypes import wintypes as w

        class BasicLimits(c.Structure):
            _fields_ = [("times", c.c_longlong * 2), ("flags", w.DWORD), ("working", c.c_size_t * 2),
                        ("active", w.DWORD), ("affinity", c.c_size_t), ("priority", w.DWORD), ("schedule", w.DWORD)]

        class ExtendedLimits(c.Structure):
            _fields_ = [("basic", BasicLimits), ("io", c.c_ulonglong * 6), ("process", c.c_size_t),
                        ("job_and_peaks", c.c_size_t * 3)]

        kernel = c.WinDLL("kernel32")
        kernel.CreateJobObjectW.restype = kernel.GetCurrentProcess.restype = w.HANDLE
        job = w.HANDLE(kernel.CreateJobObjectW(None, None))
        limits = ExtendedLimits()
        limits.basic.flags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
        limits.process = bound
        # The anonymous job handle lives only until this worker exits.
        if not (job and kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits))
                and kernel.AssignProcessToJobObject(job, w.HANDLE(kernel.GetCurrentProcess()))):
            raise OverflowError()


def worker(ext):
    out = Fields()
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise OverflowError()
        if ext == ".pdf":
            read_pdf(raw, out)
        else:
            read_image(raw, ext, out)
        return out.items
    except ImportError:
        risk = MISSING
    except (OverflowError, MemoryError, RecursionError):
        risk = LIMIT
    except Exception:
        risk = UNKNOWN
    return out.items[:MAX_ITEMS - 1] + [(risk, "文件结构", "", "")]


def inspect_media(data, ext, reason, *, limit=MAX_FINDINGS):
    label = "PDF" if ext == ".pdf" else "图片"
    if len(data) > MAX_BYTES:
        return label, [(LIMIT, "文件结构", "")]
    env = {k: v for k, v in os.environ.items()
           if k.upper() in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "LANG", "LC_ALL")}
    try:
        # -I ignores the checkout, user site, and PYTHONPATH even under a -S Git hook.
        command = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "--worker", ext]
        proc = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env=env, timeout=TIMEOUT, cwd=Path(sys.executable).parent, check=True)
        items = json.loads(proc.stdout)
        if not isinstance(items, list) or len(items) > MAX_ITEMS:
            raise ValueError()
        found = {}
        for rule, area, loc, value in items:
            if (rule and rule not in ADVICE) or area not in AREAS or not LOCATION.fullmatch(loc):
                raise ValueError()
            if rule:
                found.setdefault((rule, area), loc)
            else:
                for start in range(0, len(value), 7680):
                    match = reason(value[start:start + 8192])
                    if match:
                        found.setdefault((match, area), loc)
        rows = [(rule, area, loc) for (rule, area), loc in found.items()]
    except subprocess.TimeoutExpired:
        rows = [(LIMIT, "文件结构", "")]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, RecursionError):
        rows = [(UNKNOWN, "文件结构", "")]
    # Reserve space for incomplete checks alongside definite hits and identity warnings.
    groups = [[], [], []]
    for row in rows:
        rule = row[0]
        rank = 1 if rule == IDENTITY else 2 if rule in ADVICE and rule != GPS else 0
        groups[rank].append(row)
    result = []
    for i, group in enumerate(groups):
        reserve = sum(bool(g) for g in groups[i+1:])
        result.extend(group[:max(0, limit - len(result) - reserve)])
    return label, result


if __name__ == "__main__" and sys.argv[1:2] == ["--worker"]:
    class ParseWarnings(logging.Handler):
        def emit(self, record):
            # Keep parser messages private and make unsupported encodings fail closed.
            self.unreadable = True

    notices = ParseWarnings()
    logging.basicConfig(level=logging.WARNING, handlers=[notices], force=True)
    warnings.simplefilter("error")
    warnings.simplefilter("ignore", DeprecationWarning)
    try:
        worker_budget()
        rows = worker(sys.argv[2])
    except (MemoryError, OverflowError, OSError):
        rows = [(LIMIT, "文件结构", "", "")]
    if getattr(notices, "unreadable", False):
        rows = rows[:MAX_ITEMS - 1] + [(UNKNOWN, "文件结构", "", "")]
    sys.stdout.buffer.write(json.dumps(rows, ensure_ascii=True).encode("ascii"))

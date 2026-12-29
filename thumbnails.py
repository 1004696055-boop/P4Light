"""Read Photoshop image resources without loading layers. Local cache holds previews only."""
import hashlib
import io
import os
from pathlib import Path
import struct
import tempfile

from PIL import Image, ImageOps

import cache_store
from perforce import APP_DIR, UserError, stamp

PHOTOSHOP = {'.psd', '.psb'}
RASTER = {'.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp', '.tif', '.tiff', '.tga'}
PREVIEWABLE = PHOTOSHOP | RASTER
MAX_REMOTE = 12 * 1024 * 1024
CACHE = APP_DIR / 'thumbs'


class RemoteResources:
    """Seek over XMP/ICC data rather than fetching the entire resource section."""
    def __init__(self, p, entry):
        self.p, self.entry = p, entry
        self.start = self.pos = self.requests = 0
        self.buf = b''

    def tell(self):
        return self.pos

    def seek(self, offset, whence):
        if whence != io.SEEK_CUR or not 0 <= self.pos + offset <= self.entry.size:
            raise EOFError
        self.pos += offset

    def read(self, size):
        if self.pos + size > self.start + len(self.buf):
            if self.requests >= 8 or size > 2 * 1024 * 1024:
                raise EOFError
            self.requests += 1
            self.start = self.pos
            self.buf = self.p.read_bytes(self.entry, max(128 * 1024, size), self.pos)
        index = self.pos - self.start
        self.pos += size
        return self.buf[index:index + size]


def _read(fp, n):
    data = fp.read(n)
    if len(data) != n:
        raise EOFError
    return data


def _resources(fp):
    def uint(n):
        return int.from_bytes(_read(fp, n), 'big')

    fp.seek(uint(4), io.SEEK_CUR)  # Color mode data.
    length = uint(4)
    end = fp.tell() + length
    while fp.tell() + 12 <= end:
        if _read(fp, 4) not in (b'8BIM', b'MeSa'):
            raise EOFError
        resource = uint(2)
        name_len = uint(1)
        fp.seek(name_len + (name_len + 1) % 2, io.SEEK_CUR)
        size = uint(4)
        start = fp.tell()
        if start + size > end:
            raise EOFError
        yield resource, size
        fp.seek(start + size + size % 2 - fp.tell(), io.SEEK_CUR)
    fp.seek(end - fp.tell(), io.SEEK_CUR)


def photoshop_thumb(fp):
    if _read(fp, 26)[:6] not in (b'8BPS\x00\x01', b'8BPS\x00\x02'):
        return None
    for resource, size in _resources(fp):
        if resource in (1033, 1036) and 28 < size < 8 * 1024 * 1024:
            fmt, w, h, stride, _, _, _, _ = struct.unpack('>6I2H', _read(fp, 28))
            if not 0 < w * h <= 4096 * 4096:
                return None
            data = _read(fp, size - 28)
            if fmt == 1:
                with Image.open(io.BytesIO(data), formats=('JPEG',)) as jpg:
                    if jpg.size != (w, h):
                        return None
                    image = jpg.convert('RGB')
            elif fmt == 0:
                image = Image.frombytes('RGB', (w, h), data, 'raw', 'RGB', stride)
            else:
                return None
            if resource == 1033:
                image = Image.merge('RGB', image.split()[::-1])
            return image
    return None


def photoshop_composite(path):
    """Read the merged RGB planes at native size, never layer data or a thumbnail."""
    try:
        with path.open('rb') as fp:
            magic, version, channels, h, w, depth, mode = struct.unpack('>4sH6xHIIHH', _read(fp, 26))
            if (magic != b'8BPS' or version not in (1, 2) or not 3 <= channels <= 56
                    or depth != 8 or mode != 3 or not w or not h or max(w, h) > 300_000):
                raise ValueError
            if w * h > 160_000_000:
                raise UserError(f'{path.name} 的原尺寸为 {w} × {h}，超过 1.6 亿像素的合成图读取上限。')
            profile = None
            for kind, length in _resources(fp):
                if kind == 1057 and (length < 5 or not _read(fp, 5)[4]):
                    raise ValueError  # VersionInfo: no real merged data
                if kind == 1039 and 0 < length <= 4 * 1024 * 1024:
                    profile = _read(fp, length)
            fp.seek(int.from_bytes(_read(fp, 4 * version), 'big'), io.SEEK_CUR)  # Layers and masks
            compression = int.from_bytes(_read(fp, 2), 'big')
            # Decode matching RGB strips together so we never hold three full planes
            # and a full-resolution composite in memory at the same time.
            rows = max(1, 2_000_000 // w)
            heights = [min(rows, h-y) for y in range(0, h, rows)]
            if compression == 1:
                fmt = '>I' if version == 2 else '>H'
                lengths = [[sum(n for n, in struct.iter_unpack(fmt, _read(fp, count * 2 * version)))
                            for count in heights] for _ in range(3)]
                fp.seek((channels - 3) * h * 2 * version, io.SEEK_CUR)
            elif compression == 0:
                lengths = [[w * count for count in heights]] * 3
            else:
                raise ValueError
            offsets = [fp.tell(), fp.tell() + sum(lengths[0])]
            offsets.append(offsets[1] + sum(lengths[1]))
            if offsets[2] + sum(lengths[2]) > path.stat().st_size:
                raise EOFError
            decoder = 'packbits' if compression else 'raw'
            composite = Image.new('RGB', (w, h))
            for block, count in enumerate(heights):
                planes = []
                for i in range(3):
                    n = lengths[i][block]
                    if not 0 < n <= 2 * w * count:
                        raise ValueError
                    fp.seek(offsets[i])
                    planes.append(Image.frombytes('L', (w, count), _read(fp, n), decoder, 'L'))
                    offsets[i] += n
                composite.paste(Image.merge('RGB', planes), (0, block * rows))
        composite.info['icc_profile'] = profile
        return composite
    except (EOFError, ValueError, OSError, struct.error) as exc:
        raise UserError(f'{path.name} 无法读取原尺寸合成图。请开启最大兼容性并保存为 RGB 8 位 PSD/PSB'
                        '（原始或 RLE）。不会改发缩略图或源文件。') from exc


def native_jpeg(path):
    """Use the revision's composite, never the card thumbnail or Photoshop resource."""
    if path.suffix.lower() in PHOTOSHOP:
        image = photoshop_composite(path)
    else:
        with Image.open(path) as original:
            image = ImageOps.exif_transpose(original)
    profile = image.info.get('icc_profile') if image.mode in ('RGB', 'RGBA') else None
    if 'A' in image.getbands() or 'transparency' in image.info:
        rgba = image.convert('RGBA')
        image = Image.new('RGB', rgba.size, 'white')
        image.paste(rgba, mask=rgba.getchannel('A'))
    elif image.mode != 'RGB':
        image = image.convert('RGB')
    out = io.BytesIO()
    image.save(out, 'JPEG', quality=96, subsampling=0, icc_profile=profile)
    return out.getvalue()


def photoshop_png(path):
    composite = photoshop_composite(path)
    out = io.BytesIO()
    composite.save(out, 'PNG', compress_level=3, icc_profile=composite.info.get('icc_profile'))
    return out.getvalue()


def detail_pixels(path, expected, edge):
    """Decode on demand only. File cards continue to use the lightweight resource thumbnail."""
    if stamp(path) != expected:
        raise UserError('本地文件已变化，请刷新。')
    image = photoshop_composite(path)
    native = image.size
    image.thumbnail((edge, edge), Image.Resampling.LANCZOS, reducing_gap=2.0)
    if stamp(path) != expected:
        raise UserError('读取时文件已变化，请刷新。')
    return image.tobytes(), image.size, native


def jpeg(im, edge):
    im.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    im = ImageOps.exif_transpose(im)
    if im.has_transparency_data:
        bg = Image.new('RGB', im.size, '#f3f5f8')
        bg.paste(im, mask=im.convert('RGBA').getchannel('A'))
        im = bg
    out = io.BytesIO()
    im.convert('RGB').save(out, 'JPEG', quality=90)
    return out.getvalue()


def local_preview(path, edge=1024):
    suffix = path.suffix.lower()
    if suffix in PHOTOSHOP:
        with path.open('rb') as stream:
            thumb = photoshop_thumb(stream)
            if thumb:
                return jpeg(thumb, edge)
        if path.stat().st_size > 128 * 1024 * 1024 or suffix == '.psb':
            raise UserError('此文件未嵌入 Photoshop 缩略图。')
    elif suffix not in RASTER:
        raise UserError('不支持该格式的图片预览。')
    with Image.open(path) as image:
        image.draft('RGB', (edge, edge))
        return jpeg(image, edge)


def preview(p, entry):
    suffix = Path(entry.rel).suffix.lower()
    if suffix not in PREVIEWABLE:
        return None
    path = p.path(entry.rel)
    version = (p.cfg.port, p.cfg.user, p.cfg.depot, entry.rel, entry.rev, entry.date,
               str(path) if entry.local else '', entry.local)
    target = CACHE / (hashlib.sha256(repr(version).encode()).hexdigest() + '.jpg')
    try:
        return target.read_bytes()
    except FileNotFoundError:
        pass
    if entry.local:
        if stamp(path) != entry.local:
            raise UserError('本地文件已变化，请刷新。')
        data = local_preview(path, 640)
    elif suffix in PHOTOSHOP:
        # P4 2024.2 supports bounded print. Never sync or fetch full PSD/PSB just for a thumbnail.
        try:
            im = photoshop_thumb(RemoteResources(p, entry))
        except EOFError:
            im = None
        if not im:
            raise UserError('文件头中未找到可用缩略图。')
        data = jpeg(im, 640)
    elif 0 < entry.size <= MAX_REMOTE:
        with Image.open(io.BytesIO(p.read_bytes(entry, entry.size))) as im:
            im.draft('RGB', (640, 640))
            data = jpeg(im, 640)
    else:
        raise UserError('大图请先同步到本地再预览。')
    CACHE.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=CACHE, prefix=f'{target.stem}.{os.getpid()}-', suffix='.tmp', delete=False) as temp:
        temp.write(data)
    os.replace(temp.name, target)
    cache_store.changed.set()
    return data

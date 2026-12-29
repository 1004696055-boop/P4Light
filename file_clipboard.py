"""Windows Explorer file lists and full-size, pasteable image data."""
import io
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from perforce import UserError, stamp
from thumbnails import native_jpeg

IMAGE_TYPES = {'.jpg', '.jpeg', '.gif', '.psd', '.psb'}


def pasted_files():
    data = QApplication.clipboard().mimeData()
    urls = data.urls() if data and data.hasUrls() else []
    if not urls or any(not u.isLocalFile() or u.host() for u in urls):
        return []
    paths = [Path(u.toLocalFile()) for u in urls]
    return paths if all(p.is_absolute() and p.name for p in paths) else []


def file_data(paths):
    data = QMimeData()
    data.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])  # Qt exports CF_HDROP.
    data.setData('application/x-qt-windows-mime;value="Preferred DropEffect"', (1).to_bytes(4, 'little'))
    return data


def image_pixels(path):
    before = stamp(path)
    if not before:
        raise UserError('文件已不存在，请刷新目录。')
    jpeg = None
    if path.suffix.lower() in ('.jpg', '.jpeg'):
        with Image.open(path) as src:
            if src.format == 'JPEG' and src.mode == 'RGB' and src.getexif().get(274, 1) == 1:
                jpeg = path.read_bytes()
    if not jpeg:
        jpeg = native_jpeg(path)  # GIF first frame; PSD/PSB merged image, never the thumbnail.
    image = QImage.fromData(jpeg, 'JPEG')
    if image.isNull():
        # A large composite can exceed Qt's image reader allocation limit.
        with Image.open(io.BytesIO(jpeg)) as src:
            rgb = src.convert('RGB')
            image = QImage(rgb.tobytes(), rgb.width, rgb.height, rgb.width * 3, QImage.Format_RGB888).copy()
    if image.isNull() or stamp(path) != before:
        raise UserError('原图无法读取或已变化，请刷新后重试。')
    return jpeg, image


def image_data(jpeg, image):
    data = QMimeData()
    data.setImageData(image)  # Qt exposes a native bitmap for Photoshop and chat editors.
    data.setData('image/jpeg', jpeg)
    data.setData('application/x-qt-windows-mime;value="JFIF"', jpeg)
    return data


def export_files(p, entries, directory, progress):
    manifest = directory / '.p4light-files'
    if not any(e.name.casefold() == manifest.name for e in entries):
        manifest.write_text('\n'.join(e.name for e in entries), encoding='utf-8')
    current = p.stat_files([p.spec(e.rel) for e in entries])
    paths = []
    for i, entry in enumerate(entries):
        latest = current.get(entry.rel)
        if not latest or not latest.rev or latest.rev != entry.rev:
            raise UserError(f'{entry.name} 的 Depot 版本已变化，请刷新后再复制。')
        def report(fraction):
            progress((i + fraction, len(entries), f'读取 #{entry.rev} · {entry.name}'))
        report(0)
        paths.append(p.export_revision(latest, directory, report))
    return paths

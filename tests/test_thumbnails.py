import io
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from PIL import Image
from perforce import UserError, stamp
from thumbnails import RemoteResources, detail_pixels, native_jpeg, photoshop_png, photoshop_thumb


def resource(number, data):
    return b'8BIM' + struct.pack('>H2xI', number, len(data)) + data + b'\0' * (len(data) % 2)


class PhotoshopTests(unittest.TestCase):
    def test_skips_large_metadata_in_psd_and_psb(self):
        thumb = io.BytesIO()
        Image.new('RGB', (32, 8), (100, 45, 120)).save(thumb, 'JPEG')
        data = struct.pack('>6I2H', 1, 32, 8, 96, 768, len(thumb.getvalue()), 24, 1) + thumb.getvalue()
        blocks = resource(1060, b'x' * 4_000_001) + resource(1036, data)
        for version in (1, 2):
            file = b'8BPS' + struct.pack('>H24xI', version, len(blocks)) + blocks
            calls = []
            def read_bytes(entry, amount, offset):
                calls.append((amount, offset))
                return file[offset:offset + amount]
            remote = RemoteResources(SimpleNamespace(read_bytes=read_bytes), SimpleNamespace(size=len(file)))
            self.assertEqual(photoshop_thumb(remote).size, (32, 8))
            self.assertEqual(photoshop_thumb(io.BytesIO(file)).size, (32, 8))
            self.assertEqual(len(calls), 2)
            self.assertGreater(calls[1][1], 4_000_000)
            self.assertLess(sum(call[0] for call in calls), 300000)

    def test_detail_uses_composite_not_the_embedded_thumbnail(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / '合成.psd'
            header = struct.pack('>4sH6xHIIHHIIIH', b'8BPS', 1, 3, 720, 1440, 8, 3, 0, 0, 0, 0)
            path.write_bytes(header + b''.join(bytes([v]) * (720 * 1440) for v in (60, 100, 160)))
            with Image.open(io.BytesIO(native_jpeg(path))) as jpg:
                self.assertEqual((jpg.format, jpg.size), ('JPEG', (1440, 720)))
            original = stamp(path)
            data, size, native = detail_pixels(path, original, 900)
            self.assertEqual((size, native), ((900, 450), (1440, 720)))
            self.assertEqual(data[:3], bytes([60, 100, 160]))
            path.write_bytes(b'changed')
            with self.assertRaisesRegex(UserError, '变化'):
                detail_pixels(path, original, 900)

    def test_composite_strips_and_size_limit(self):
        from thumbnails import photoshop_composite
        with TemporaryDirectory() as folder:
            path = Path(folder) / '分块.psd'
            def header(w, h, compression):
                return struct.pack('>4sH6xHIIHHIIIH', b'8BPS', 1, 3, h, w, 8, 3, 0, 0, 0, compression)
            w, h = 2048, 1000
            for rle in (0, 1):
                rows = [bytes([v + y % 10]) for v in (10, 30, 50) for y in range(h)]
                if rle:
                    pixels = struct.pack('>H', 32) * len(rows) + b''.join((b'\x81' + n)*16 for n in rows)
                else:
                    pixels = b''.join(n*w for n in rows)
                path.write_bytes(header(w, h, rle) + pixels)
                image = photoshop_composite(path)
                self.assertEqual(image.getpixel((0, 0)), (10, 30, 50))
                self.assertEqual(image.getpixel((w-1, h-1)), (19, 39, 59))
            path.write_bytes(header(9600, 10800, 0))
            with self.assertRaises(UserError) as truncated:
                photoshop_composite(path)
            self.assertIsInstance(truncated.exception.__cause__, EOFError)
            path.write_bytes(header(16001, 10000, 0))
            with self.assertRaisesRegex(UserError, '16001 × 10000'):
                photoshop_composite(path)

    def test_invalid(self):
        self.assertIsNone(photoshop_thumb(io.BytesIO(b'not photoshop' * 5)))
        with self.assertRaises(EOFError):
            photoshop_thumb(io.BytesIO(b'8BPS'))

    def test_native_rgb_psd_psb_raw_and_packbits(self):
        with TemporaryDirectory() as folder:
            for version, ext in ((1, '.psd'), (2, '.psb')):
                path = Path(folder) / ('native' + ext)
                header = struct.pack('>4sH6xHIIHHI', b'8BPS', version, 4, 2, 3, 8, 3, 0)
                resources = resource(1057, b'\0\0\0\1\1') + resource(1039, b'my profile')
                header += struct.pack('>I',len(resources)) + resources + (9).to_bytes(4 * version,'big') + b'not image'
                for rle in (0, 1):
                    data = struct.pack('>H',rle)
                    if rle:
                        data += (4).to_bytes(2 * version,'big') * 8
                    data += b''.join((b'\2' if rle else b'') + bytes(range(i,i+3)) for i in range(0,24,3))
                    path.write_bytes(header + data)
                    with Image.open(io.BytesIO(native_jpeg(path))) as jpg:
                        self.assertEqual((jpg.format, jpg.size, jpg.info['icc_profile']), ('JPEG', (3, 2), b'my profile'))
                    with Image.open(io.BytesIO(photoshop_png(path))) as png:
                        self.assertEqual((png.format, png.size), ('PNG', (3, 2)))
                        self.assertEqual(png.getpixel((2,1)), (5,11,17))
                        self.assertEqual(png.info['icc_profile'], b'my profile')
                for bad in [header + data[:4], header + b'\0\2', (header + data).replace(resources, resource(1057, b'\0\0\0\1\0') + resource(1039,b'my profile'))]:
                    path.write_bytes(bad)
                    with self.assertRaisesRegex(UserError, '原尺寸'):
                        photoshop_png(path)

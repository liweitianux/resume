r"""MD5 digest self-embedding build pass.

This module implements the *mechanism* of embedding a PDF's own MD5 digest
into itself using a pre-computed MD5 collision prefix (UniColl style).

It is deliberately generic: no personal prefix, no author name, and no
pre-built collision template are included here. To use it you need:

1. A collision template PDF (e.g. ``optimized.pdf``) that contains 512
   switchable 128-byte blocks and a SHA-256 checksum file beside it
   (``optimized.sha256``). Generating that template requires running an
   MD5 collision search (HashClash / UniColl) against your own document
   prefix and is out of scope of this script.
2. A document whose last page contains exactly one marker
   ``\special{pdf:content /ResumeHash MP}``. The marker is replaced by the
   MD5 hash strip during the build.

Run:

    python3 md5-hashquine/build.py resume-zh.pdf
    python3 md5-hashquine/build.py --check resume-zh.pdf

The script rewrites ``resume-zh.pdf`` in place and prints the resulting
MD5 digest. The end result is a self-referential PDF: its displayed MD5
equals its actual MD5.
"""

import hashlib
import re
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

cache = Path(__file__).resolve().parent / '.cache'
sys.path.insert(0, str(cache))
try:
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, read_object
    from fontTools.pens.basePen import BasePen
    from fontTools.ttLib import TTFont
except ImportError:
    sys.exit('Run `make zh` (or install pypdf and fontTools) to satisfy build dependencies')

# Collision template: header plus 32 JPEG objects, never the example document.
# Provide your own optimized.pdf and optimized.sha256; this script only
# verifies and consumes them.
TEMPLATE = Path(__file__).resolve().parent / 'optimized.pdf'


def image_prefix():
    data = TEMPLATE.read_bytes()
    checksum_file = TEMPLATE.with_suffix('.sha256')
    if checksum_file.exists():
        expected = checksum_file.read_text().strip()
        if hashlib.sha256(data).hexdigest() != expected:
            sys.exit('Unexpected hashquine template SHA-256')
    # Only the header and 32 JPEG objects, never the example document.
    return data[:225344]


# Unique pixel signatures of the pinned 8x16 images, in 0-9, a-f order.
# Positive offsets require black, negative offsets require white (row-major).
SIGNATURES = [
    (28, 32), (43,), (-16, 66), (-33, 50), (-19,), (-29, 16), (-17, 50), (-33, 16),
    (17, 56), (21, 54), (-20,), (-22, 16, 21), (-17, 30), (-21, 16), (16, 94), (-85, 41),
]


class Outline(BasePen):
    def __init__(self, glyphs):
        super().__init__(glyphs)
        self.path = []
        self.x = 0

    def _moveTo(self, p):
        self.path.append('%d %d m' % (p[0] + self.x, p[1]))

    def _lineTo(self, p):
        self.path.append('%d %d l' % (p[0] + self.x, p[1]))

    def _curveToOne(self, a, b, c):
        coords = (a[0] + self.x, a[1], b[0] + self.x, b[1], c[0] + self.x, c[1])
        self.path.append('%d %d %d %d %d %d c' % coords)

    def _closePath(self):
        self.path.append('h')


class ResumeWriter(PdfWriter):
    def __init__(self, reader, prefix=None):
        super().__init__()
        self.prefix = image_prefix() if prefix is None else prefix
        # Reserve IDs before cloning so links, outlines and fonts are remapped.
        self._objects = [None] * 32
        self._info_obj = None
        self._root_object = reader.root_object.clone(self)
        self.last_page = reader.pages[-1].indirect_reference.clone(self).get_object()
        self.add_metadata(reader.metadata)

    def _write_pdf_structure(self, stream):
        # Re-serializing even one byte before the collisions breaks the prefix.
        stream.write(self.prefix)
        offsets = [m.start() for m in re.finditer(rb'(?m)^\d+ 0 obj\n', self.prefix)]
        for number, obj in enumerate(self._objects[32:], 33):
            offsets.append(stream.tell())
            stream.write(f'{number} 0 obj\n'.encode())
            obj.write_to_stream(stream)
            stream.write(b'\nendobj\n')
        return offsets, [0]

    def hash_strip(self, color):
        font_path = subprocess.check_output(['fc-match', '-f', '%{file}', 'IBM Plex Mono'])
        font = TTFont(font_path.decode())
        glyphs = font.getGlyphSet()
        scale = 8 / font['head'].unitsPerEm
        images = ' '.join(f'/D{i} {i+1} 0 R' for i in range(32))
        commands = [color + ' rg']
        states = []
        for char, signature in zip('0123456789abcdef', SIGNATURES):
            # Magnify each test pixel over its entire cell. Lighten computes
            # the maximum mismatch; invert once to get the glyph opacity.
            mask = DecodedStreamObject()
            mask.update(read_object(BytesIO(f'''<< /Type /XObject /Subtype /Form
                /BBox [0 -2 160 8] /Group << /S /Transparency /CS /DeviceRGB /I true >>
                /Resources << /XObject << {images} >> /ExtGState <<
                /Inv << /BM /Difference >> /Max << /BM /Lighten >> >> >> >>'''.encode()), self))
            ops = []
            for pos in signature:
                row, col = divmod(abs(pos), 8)
                for i in range(32):
                    x = 5 * i
                    # Center the selected pixel at (x + 2.5, 3), enlarged 4x.
                    dx = x + 2.5 - 20 * (col + 0.5)
                    dy = 3 - 40 * (15.5 - row)
                    ops.append(f'q {x} -2 5 10 re W n 160 0 0 640 {dx} {dy} cm /D{i} Do Q')
                if pos < 0:
                    ops.append('/Inv gs 1 g 0 -2 160 10 re f')
                ops.append('/Max gs')
            ops.append('/Inv gs 1 g 0 -2 160 10 re f')
            mask.set_data(' '.join(ops).encode())
            ref = self._add_object(mask.flate_encode())
            states.append(f'/S{char} << /SMask << /S /Luminosity /G {ref.idnum} 0 R >> >>')
            pen = Outline(glyphs)
            glyph = glyphs[font.getBestCmap()[ord(char)]]
            for i in range(32):
                pen.x = i * 5 / scale
                glyph.draw(pen)
            # One fill per mask: some readers consume a soft mask on restore.
            commands.append(f'q /S{char} gs {scale} 0 0 {scale} 0 0 cm')
            commands.extend(pen.path)
            commands.append('f Q')
        strip = DecodedStreamObject()
        strip.update(read_object(BytesIO(f'''<< /Type /XObject /Subtype /Form /BBox [0 -2 160 8]
            /Resources << /ExtGState << {' '.join(states)} >> >> >>'''.encode()), self))
        strip.set_data(' '.join(commands).encode())
        return self._add_object(strip.flate_encode())

    def render(self, color='0.1 0.1 0.46'):
        page = self.last_page
        resources = page['/Resources']
        images = resources.setdefault(NameObject('/XObject'), DictionaryObject()).get_object()
        marker = b'/ResumeHash MP'
        streams = [ref.get_object() for ref in page['/Contents']]
        if sum(s.get_data().count(marker) for s in streams) != 1:
            sys.exit('Expected exactly one hash marker on the last page')
        content = next(s for s in streams if marker in s.get_data())
        raw = content.get_data()
        images[NameObject('/ResumeHash')] = self.hash_strip(color)
        content.set_data(raw.replace(marker, b'/ResumeHash Do'))
        output = BytesIO()
        self.write(output)
        data = bytearray(output.getvalue())
        digest = hashlib.md5(data).hexdigest()
        # Each group has 16 JPEG scans. A short comment selects the visible
        # digit. Compensate the length change in word 2 of the next MD5 block.
        switches = list(switch_offsets(self.prefix))
        if len(switches) != 512:
            sys.exit('Invalid collision prefix')
        for i, pos in enumerate(switches):
            hide = int(i % 16 != int(digest[i // 16], 16))
            delta = hide - data[pos]
            data[pos] = hide
            word = memoryview(data)[pos + 64:pos + 67]
            word[:] = ((int.from_bytes(word, 'little') - delta) % (1 << 24)).to_bytes(3, 'little')
        if hashlib.md5(data).hexdigest() != digest:
            sys.exit('MD5 collision verification failed')
        print('Resume MD5:', digest)
        return data


def switch_offsets(data):
    for pos in range(9, 225344, 64):
        if data[pos-2:pos] == b'\xff\xfe' and data[pos+1:pos+2] == b'\x77':
            yield pos


def check(path):
    data = path.read_bytes()
    if b'/ResumeHash' not in data:
        return False
    digest = hashlib.md5(data).hexdigest()
    switches = list(switch_offsets(data))
    return len(switches) == 512 and all(
        data[pos] == int(i % 16 != int(digest[i // 16], 16))
        for i, pos in enumerate(switches)
    )


if __name__ == '__main__':
    if sys.argv[1] == '--check':
        sys.exit(0 if check(Path(sys.argv[2])) else 1)
    target = Path(sys.argv[1])
    with TemporaryDirectory(dir=target.parent) as tmp:
        pdf = Path(tmp) / target.name
        subprocess.run(['xdvipdfmx', '-E', '-o', pdf, *sys.argv[2:]], check=True)
        reader = PdfReader(pdf)
        result = ResumeWriter(reader).render()
        pages = PdfReader(BytesIO(result), strict=True).pages
        if len(pages) != len(reader.pages) or not all(p.get_contents().get_data() for p in pages):
            sys.exit('Invalid PDF page content')
        pdf.write_bytes(result)
        pdf.replace(target)

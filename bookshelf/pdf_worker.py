"""Short-lived PDF parser. Reads one document from stdin, emits a count or one PNG."""

import math
import sys
from contextlib import closing
from io import BytesIO

import pypdfium2 as pdfium
from pypdf import PdfReader


def main():
    if sys.platform.startswith("linux"):
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
        resource.setrlimit(resource.RLIMIT_AS, (768 * 1024**2,) * 2)

    number = int(sys.argv[1])
    data = sys.stdin.buffer.read()
    if not number and PdfReader(BytesIO(data)).is_encrypted:
        raise ValueError("Password-protected PDF")
    with pdfium.PdfDocument(data) as document:
        if not 1 <= len(document) <= 2000:
            raise ValueError("Unsupported page count")
        with closing(document[max(0, number - 1)]) as page:
            width, height = page.get_size()
            if not all(math.isfinite(x) and 1 <= x <= 100_000 for x in (width, height)):
                raise ValueError("Unsupported page dimensions")
            if not number:
                print(len(document))
                return
            scale = min(1600 / width, 2200 / height)
            with closing(page.render(scale=scale)) as bitmap:
                bitmap.to_pil().save(sys.stdout.buffer, "PNG", compress_level=3)


if __name__ == "__main__":
    main()

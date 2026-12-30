"""One vertical TOC chapter starts in a shared file and spans three files."""
from io import BytesIO
from zipfile import ZipFile, ZipInfo


def continued_epub():
    labels = ("前章", "续页", "末段", "后章")
    stream = BytesIO()
    with ZipFile(stream, "w") as book:
        def put(name, data):
            book.writestr(ZipInfo(name), data.encode())
        put("mimetype", "application/epub+zip")
        put("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        head = ('<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                '<head><title>潮汐与灯塔</title><style>body{writing-mode:vertical-rl}</style></head><body>')
        items, spine = [], []
        for i, label in enumerate(labels):
            items.append(f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>')
            spine.append(f'<itemref idref="c{i}"/>')
            extra = '<p id="port">开头 Harbour。</p>' if i == 0 else ''
            put(f"c{i}.xhtml", head + f'<p>{label} Harbour。</p>' + extra + '</body></html>')
        put("nav.xhtml", head + '<nav epub:type="toc"><ol><li><a href="c0.xhtml">前章</a></li>'
            '<li><a href="c0.xhtml#port">港口</a></li><li><a href="c3.xhtml">后章</a></li></ol></nav></body></html>')
        put("book.opf", '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>潮汐与灯塔</dc:title>'
            '<dc:identifier id="id">continued</dc:identifier><dc:language>zh</dc:language></metadata>'
            '<manifest><item id="nav" properties="nav" href="nav.xhtml" media-type="application/xhtml+xml"/>'
            + ''.join(items) + '</manifest><spine>' + ''.join(spine) + '</spine></package>')
    return stream.getvalue()

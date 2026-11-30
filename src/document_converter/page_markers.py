"""Page boundaries shared by Markdown consumers."""
import re

PAGE_MARKER = re.compile(r'(?m)(?:^<a id="pdf-page-(\d+)"></a>\r?\n<!-- PDF_PAGE:\1 -->[ \t]*\r?$'
                         r'|<a id="pdf-page-(\d+)"></a><!-- PDF_PAGE:\2 -->)')
LEGACY_PAGE_COMMENT = re.compile(r'(?m)^<!-- PDF_PAGE:(\d+) -->[ \t]*\r?$')


def page_number(marker: re.Match) -> int:
    return int(marker[1] or marker[2])


def inspection_markers(markdown: str) -> list[re.Match]:
    paired = list(PAGE_MARKER.finditer(markdown))
    paired_ends = {match.end() for match in paired}
    bare = [match for match in LEGACY_PAGE_COMMENT.finditer(markdown) if match.end() not in paired_ends]
    return sorted(paired + bare, key=lambda match: match.start())


def page_marker(number: int, *, inline: bool = False) -> str:
    separator = "" if inline else "\n"
    return f'<a id="pdf-page-{number}"></a>{separator}<!-- PDF_PAGE:{number} -->'

"""리포트를 아래한글 문서(HWPX) 파일로 쓴다.

HWPX는 ZIP 컨테이너 안에 OWPML XML을 담는 개방형 표준(KS X 6101)이며 한글
2014 이상이 기본 형식으로 연다. 바이너리 HWP와 달리 표준 라이브러리의
`zipfile`만으로 만들 수 있어 의존성을 추가하지 않는다.

문서는 서식 정의(`Contents/header.xml`)와 본문(`Contents/section0.xml`)으로
나뉜다. 본문의 각 문단은 header가 정의한 문단 모양(paraPr)과 글자 모양(charPr)을
번호로 참조하므로, 이 모듈은 리포트에 필요한 최소한의 모양만 정의하고
`STYLES`로 이름을 붙여 둔다.
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

# 문단 하나는 (스타일 이름, [(텍스트, 굵게), ...]) 형태다. 런 목록이 비면 빈 줄이다.
Paragraph = tuple[str, list[tuple[str, bool]]]

XML_DECLARATION = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'

# OWPML 문서가 쓰는 네임스페이스. header/section/content.hpf가 같은 선언을 공유한다.
NAMESPACES = (
    ' xmlns:ha="http://www.hancom.co.kr/hwpml/2011/app"'
    ' xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"'
    ' xmlns:hp10="http://www.hancom.co.kr/hwpml/2016/paragraph"'
    ' xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"'
    ' xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core"'
    ' xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head"'
    ' xmlns:hhs="http://www.hancom.co.kr/hwpml/2011/history"'
    ' xmlns:hm="http://www.hancom.co.kr/hwpml/2011/master-page"'
    ' xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf"'
    ' xmlns:dc="http://purl.org/dc/elements/1.1/"'
    ' xmlns:opf="http://www.idpf.org/2007/opf/"'
    ' xmlns:ooxmlchart="http://www.hancom.co.kr/hwpml/2016/ooxmlchart"'
    ' xmlns:hwpunitchar="http://www.hancom.co.kr/hwpml/2016/HwpUnitChar"'
    ' xmlns:epub="http://www.idpf.org/2007/ops"'
    ' xmlns:config="urn:oasis:names:tc:opendocument:xmlns:config:1.0"'
)

# 길이 단위는 HWPUNIT(1pt = 100). A4 세로, 좌우 30mm·위아래 20mm 여백.
PAGE_WIDTH = 59528
PAGE_HEIGHT = 84188
MARGIN_LEFT = 8504
MARGIN_RIGHT = 8504
MARGIN_TOP = 5669
MARGIN_BOTTOM = 4252
MARGIN_HEADER = 4252
MARGIN_FOOTER = 4252
LINE_SPACING_PERCENT = 160

FONT_LANGUAGES = ("HANGUL", "LATIN", "HANJA", "JAPANESE", "OTHER", "SYMBOL", "USER")
# (글꼴 id, 글꼴 이름, 계열). id 0은 본문, id 1은 제목에 쓴다.
FONTS = (
    (0, "함초롬바탕", "FCAT_MYUNGJO"),
    (1, "함초롬돋움", "FCAT_GOTHIC"),
)

# (id, 정렬, 왼쪽 여백, 내어쓰기, 문단 위 간격, 문단 아래 간격)
PARA_PROPERTIES = (
    (0, "JUSTIFY", 0, 0, 0, 300),
    (1, "CENTER", 0, 0, 0, 700),
    (2, "LEFT", 0, 0, 900, 300),
    (3, "JUSTIFY", 1000, -500, 0, 100),
    (4, "JUSTIFY", 1400, -1400, 0, 100),
    (5, "JUSTIFY", 1400, 0, 0, 200),
)

# (id, 글자 크기, 참조할 글꼴 id, 굵게, 글자색)
CHAR_PROPERTIES = (
    (0, 1000, 0, False, "#000000"),
    (1, 1000, 0, True, "#000000"),
    (2, 1800, 1, True, "#000000"),
    (3, 1300, 1, True, "#000000"),
    (4, 900, 0, False, "#595959"),
)

# 스타일 이름 -> (문단 모양 id, 글자 모양 id, 굵은 런에 쓸 글자 모양 id)
STYLES: dict[str, tuple[int, int, int]] = {
    "title": (1, 2, 2),
    "heading": (2, 3, 3),
    "meta": (0, 4, 4),
    "body": (0, 0, 1),
    "bullet": (3, 0, 1),
    "source": (4, 0, 1),
    "source_detail": (5, 4, 4),
}

PREVIEW_TEXT_LIMIT = 1000


def _fontfaces_xml() -> str:
    fonts = "".join(
        f'<hh:font id="{font_id}" face="{face}" type="TTF" isEmbedded="0">'
        f'<hh:typeInfo familyType="{family}" weight="0" proportion="0" contrast="0"'
        ' strokeVariation="0" armStyle="0" letterform="0" midline="0" xHeight="0"/>'
        "</hh:font>"
        for font_id, face, family in FONTS
    )
    faces = "".join(
        f'<hh:fontface lang="{language}" fontCnt="{len(FONTS)}">{fonts}</hh:fontface>'
        for language in FONT_LANGUAGES
    )
    return f'<hh:fontfaces itemCnt="{len(FONT_LANGUAGES)}">{faces}</hh:fontfaces>'


def _char_properties_xml() -> str:
    properties = []
    for char_id, height, font_id, bold, color in CHAR_PROPERTIES:
        per_language = " ".join(
            f'{language.lower()}="{{value}}"' for language in FONT_LANGUAGES
        )
        properties.append(
            f'<hh:charPr id="{char_id}" height="{height}" textColor="{color}"'
            ' shadeColor="none" useFontSpace="0" useKerning="0" symMark="NONE"'
            ' borderFillIDRef="1">'
            f"<hh:fontRef {per_language.format(value=font_id)}/>"
            f"<hh:ratio {per_language.format(value=100)}/>"
            f"<hh:spacing {per_language.format(value=0)}/>"
            f"<hh:relSz {per_language.format(value=100)}/>"
            f"<hh:offset {per_language.format(value=0)}/>"
            + ("<hh:bold/>" if bold else "")
            + '<hh:underline type="NONE" shape="SOLID" color="#000000"/>'
            '<hh:strikeout shape="NONE" color="#000000"/>'
            '<hh:outline type="NONE"/>'
            '<hh:shadow type="NONE" color="#B2B2B2" offsetX="10" offsetY="10"/>'
            "</hh:charPr>"
        )
    return (
        f'<hh:charProperties itemCnt="{len(CHAR_PROPERTIES)}">'
        + "".join(properties)
        + "</hh:charProperties>"
    )


def _spacing_xml(
    left: int, intent: int, space_before: int, space_after: int, scale: int
) -> str:
    """문단 여백과 줄 간격을 만든다.

    OWPML은 같은 값을 단위가 다른 두 갈래로 적는다. HwpUnitChar 네임스페이스를
    아는 편집기는 HWPUNIT 값을, 모르는 편집기는 그 두 배 값을 읽는다. scale로
    두 갈래를 같은 코드에서 만든다.
    """

    unit = ' unit="HWPUNIT"' if scale == 1 else ""
    return (
        "<hh:margin>"
        f'<hc:intent value="{intent * scale}"{unit}/>'
        f'<hc:left value="{left * scale}"{unit}/>'
        f'<hc:right value="0"{unit}/>'
        f'<hc:prev value="{space_before * scale}"{unit}/>'
        f'<hc:next value="{space_after * scale}"{unit}/>'
        "</hh:margin>"
        f'<hh:lineSpacing type="PERCENT" value="{LINE_SPACING_PERCENT}"{unit}/>'
    )


def _para_properties_xml() -> str:
    properties = []
    for para_id, align, left, intent, space_before, space_after in PARA_PROPERTIES:
        properties.append(
            f'<hh:paraPr id="{para_id}" tabPrIDRef="0" condense="0"'
            ' fontLineHeight="0" snapToGrid="1" suppressLineNumbers="0" checked="0">'
            f'<hh:align horizontal="{align}" vertical="BASELINE"/>'
            '<hh:heading type="NONE" idRef="0" level="0"/>'
            '<hh:breakSetting breakLatinWord="KEEP_WORD"'
            ' breakNonLatinWord="BREAK_WORD" widowOrphan="0" keepWithNext="0"'
            ' keepLines="0" pageBreakBefore="0" lineWrap="BREAK"/>'
            '<hh:autoSpacing eAsianEng="0" eAsianNum="0"/>'
            "<hp:switch>"
            '<hp:case hp:required-namespace='
            '"http://www.hancom.co.kr/hwpml/2016/HwpUnitChar">'
            + _spacing_xml(left, intent, space_before, space_after, 1)
            + "</hp:case><hp:default>"
            + _spacing_xml(left, intent, space_before, space_after, 2)
            + "</hp:default></hp:switch>"
            '<hh:border borderFillIDRef="1" offsetLeft="0" offsetRight="0"'
            ' offsetTop="0" offsetBottom="0" connect="0" ignoreMargin="0"/>'
            "</hh:paraPr>"
        )
    return (
        f'<hh:paraProperties itemCnt="{len(PARA_PROPERTIES)}">'
        + "".join(properties)
        + "</hh:paraProperties>"
    )


def _numberings_xml() -> str:
    """개요 번호 정의. 문단이 쓰지는 않지만 구역 설정이 id로 참조한다."""

    levels = "".join(
        f'<hh:paraHead start="1" level="{level}" align="LEFT" useInstWidth="1"'
        ' autoIndent="1" widthAdjust="0" textOffsetType="PERCENT" textOffset="50"'
        f' numFormat="DIGIT" charPrIDRef="4294967295" checkable="0">^{level}.'
        "</hh:paraHead>"
        for level in range(1, 8)
    )
    return (
        '<hh:numberings itemCnt="1">'
        f'<hh:numbering id="1" start="0">{levels}</hh:numbering>'
        "</hh:numberings>"
    )


def _header_xml() -> str:
    return (
        XML_DECLARATION
        + f'<hh:head{NAMESPACES} version="1.4" secCnt="1">'
        '<hh:beginNum page="1" footnote="1" endnote="1" pic="1" tbl="1"'
        ' equation="1"/>'
        "<hh:refList>"
        + _fontfaces_xml()
        + '<hh:borderFills itemCnt="1">'
        '<hh:borderFill id="1" threeD="0" shadow="0" centerLine="NONE"'
        ' breakCellSeparateLine="0">'
        '<hh:slash type="NONE" Crooked="0" isCounter="0"/>'
        '<hh:backSlash type="NONE" Crooked="0" isCounter="0"/>'
        '<hh:leftBorder type="NONE" width="0.1 mm" color="#000000"/>'
        '<hh:rightBorder type="NONE" width="0.1 mm" color="#000000"/>'
        '<hh:topBorder type="NONE" width="0.1 mm" color="#000000"/>'
        '<hh:bottomBorder type="NONE" width="0.1 mm" color="#000000"/>'
        '<hh:diagonal type="SOLID" width="0.1 mm" color="#000000"/>'
        "</hh:borderFill></hh:borderFills>"
        + _char_properties_xml()
        + '<hh:tabProperties itemCnt="1">'
        '<hh:tabPr id="0" autoTabLeft="0" autoTabRight="0"/>'
        "</hh:tabProperties>"
        + _numberings_xml()
        + _para_properties_xml()
        + '<hh:styles itemCnt="1">'
        '<hh:style id="0" type="PARA" name="바탕글" engName="Normal"'
        ' paraPrIDRef="0" charPrIDRef="0" nextStyleIDRef="0" langID="1042"'
        ' lockForm="0"/>'
        "</hh:styles>"
        '<hh:memoProperties itemCnt="1">'
        '<hh:memoPr id="0" width="15591" lineWidth="1" lineType="SOLID"'
        ' lineColor="#000000" fillColor="#CCFF99" activeColor="#FFFF99"'
        ' memoType="NOMAL"/>'
        "</hh:memoProperties>"
        "</hh:refList>"
        '<hh:compatibleDocument targetProgram="HWP201X">'
        "<hh:layoutCompatibility/>"
        "</hh:compatibleDocument>"
        "<hh:docOption>"
        '<hh:linkinfo path="" pageInherit="0" footnoteInherit="0"/>'
        "</hh:docOption>"
        "</hh:head>"
    )


def _sec_pr_xml() -> str:
    """구역 설정. 용지 크기와 여백을 정하며 첫 문단의 첫 런 안에 들어간다."""

    return (
        '<hp:secPr id="" textDirection="HORIZONTAL" spaceColumns="1134"'
        ' tabStop="8000" tabStopVal="4000" tabStopUnit="HWPUNIT"'
        ' outlineShapeIDRef="1" memoShapeIDRef="0" textVerticalWidthHead="0"'
        ' masterPageCnt="0">'
        '<hp:grid lineGrid="0" charGrid="0" wonggojiFormat="0"/>'
        '<hp:startNum pageStartsOn="BOTH" page="0" pic="0" tbl="0" equation="0"/>'
        '<hp:visibility hideFirstHeader="0" hideFirstFooter="0"'
        ' hideFirstMasterPage="0" border="SHOW_ALL" fill="SHOW_ALL"'
        ' hideFirstPageNum="0" hideFirstEmptyLine="0" showLineNumber="0"/>'
        '<hp:lineNumberShape restartType="0" countBy="0" distance="0"'
        ' startNumber="0"/>'
        f'<hp:pagePr landscape="WIDELY" width="{PAGE_WIDTH}"'
        f' height="{PAGE_HEIGHT}" gutterType="LEFT_ONLY">'
        f'<hp:margin header="{MARGIN_HEADER}" footer="{MARGIN_FOOTER}" gutter="0"'
        f' left="{MARGIN_LEFT}" right="{MARGIN_RIGHT}" top="{MARGIN_TOP}"'
        f' bottom="{MARGIN_BOTTOM}"/>'
        "</hp:pagePr>"
        "<hp:footNotePr>"
        '<hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")"'
        ' supscript="0"/>'
        '<hp:noteLine length="-1" type="SOLID" width="0.12 mm" color="#000000"/>'
        '<hp:noteSpacing betweenNotes="283" belowLine="567" aboveLine="850"/>'
        '<hp:numbering type="CONTINUOUS" newNum="1"/>'
        '<hp:placement place="EACH_COLUMN" beneathText="0"/>'
        "</hp:footNotePr>"
        "<hp:endNotePr>"
        '<hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")"'
        ' supscript="0"/>'
        '<hp:noteLine length="14692344" type="SOLID" width="0.12 mm"'
        ' color="#000000"/>'
        '<hp:noteSpacing betweenNotes="0" belowLine="567" aboveLine="850"/>'
        '<hp:numbering type="CONTINUOUS" newNum="1"/>'
        '<hp:placement place="END_OF_DOCUMENT" beneathText="0"/>'
        "</hp:endNotePr>"
        '<hp:pageBorderFill type="BOTH" borderFillIDRef="1" textBorder="PAPER"'
        ' headerInside="0" footerInside="0" fillArea="PAPER">'
        '<hp:offset left="1417" right="1417" top="1417" bottom="1417"/>'
        "</hp:pageBorderFill>"
        '<hp:pageBorderFill type="EVEN" borderFillIDRef="1" textBorder="PAPER"'
        ' headerInside="0" footerInside="0" fillArea="PAPER">'
        '<hp:offset left="1417" right="1417" top="1417" bottom="1417"/>'
        "</hp:pageBorderFill>"
        '<hp:pageBorderFill type="ODD" borderFillIDRef="1" textBorder="PAPER"'
        ' headerInside="0" footerInside="0" fillArea="PAPER">'
        '<hp:offset left="1417" right="1417" top="1417" bottom="1417"/>'
        "</hp:pageBorderFill>"
        "</hp:secPr>"
        '<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1"'
        ' sameSz="1" sameGap="0"/></hp:ctrl>'
    )


def _runs_xml(style: str, runs: list[tuple[str, bool]]) -> str:
    _, char_id, bold_char_id = STYLES[style]
    if not runs:
        return f'<hp:run charPrIDRef="{char_id}"><hp:t></hp:t></hp:run>'

    return "".join(
        f'<hp:run charPrIDRef="{bold_char_id if bold else char_id}">'
        f"<hp:t>{escape(text)}</hp:t></hp:run>"
        for text, bold in runs
    )


def _section_xml(paragraphs: list[Paragraph]) -> str:
    body = []
    for index, (style, runs) in enumerate(paragraphs):
        para_id, char_id, _ = STYLES[style]
        # 구역 설정은 문서에서 한 번, 첫 문단의 첫 런에만 들어간다.
        sec_pr = (
            f'<hp:run charPrIDRef="{char_id}">{_sec_pr_xml()}</hp:run>'
            if index == 0
            else ""
        )
        body.append(
            f'<hp:p id="{index}" paraPrIDRef="{para_id}" styleIDRef="0"'
            ' pageBreak="0" columnBreak="0" merged="0">'
            + sec_pr
            + _runs_xml(style, runs)
            + "</hp:p>"
        )

    return XML_DECLARATION + f"<hs:sec{NAMESPACES}>" + "".join(body) + "</hs:sec>"


def _content_hpf_xml(doc_title: str) -> str:
    return (
        XML_DECLARATION
        + f'<opf:package{NAMESPACES} version="" unique-identifier="" id="">'
        "<opf:metadata>"
        f"<opf:title>{escape(doc_title)}</opf:title>"
        "<opf:language>ko</opf:language>"
        "</opf:metadata>"
        "<opf:manifest>"
        '<opf:item id="header" href="Contents/header.xml"'
        ' media-type="application/xml"/>'
        '<opf:item id="section0" href="Contents/section0.xml"'
        ' media-type="application/xml"/>'
        '<opf:item id="settings" href="settings.xml"'
        ' media-type="application/xml"/>'
        "</opf:manifest>"
        "<opf:spine>"
        '<opf:itemref idref="header" linear="yes"/>'
        '<opf:itemref idref="section0" linear="yes"/>'
        "</opf:spine>"
        "</opf:package>"
    )


def _preview_text(paragraphs: list[Paragraph]) -> str:
    """탐색기 미리 보기에 쓰이는 평문. 본문 앞부분만 담는다."""

    lines = ["".join(text for text, _ in runs) for _, runs in paragraphs]
    return "\n".join(lines)[:PREVIEW_TEXT_LIMIT]


CONTAINER_XML = (
    XML_DECLARATION
    + '<ocf:container'
    ' xmlns:ocf="urn:oasis:names:tc:opendocument:xmlns:container"'
    ' xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf">'
    "<ocf:rootfiles>"
    '<ocf:rootfile full-path="Contents/content.hpf"'
    ' media-type="application/hwpml-package+xml"/>'
    '<ocf:rootfile full-path="Preview/PrvText.txt" media-type="text/plain"/>'
    "</ocf:rootfiles></ocf:container>"
)

MANIFEST_XML = (
    XML_DECLARATION
    + '<odf:manifest'
    ' xmlns:odf="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>'
)

VERSION_XML = (
    XML_DECLARATION
    + '<hv:HCFVersion xmlns:hv="http://www.hancom.co.kr/hwpml/2011/version"'
    ' tagetApplication="WORDPROCESSOR" major="5" minor="1" micro="1"'
    ' buildNumber="0" os="1" xmlVersion="1.4" application="Hancom Office Hangul"'
    ' appVersion="9, 1, 1, 5656 WIN32LEWindows_Unknown_Version"/>'
)

SETTINGS_XML = (
    XML_DECLARATION
    + '<ha:HWPApplicationSetting'
    ' xmlns:ha="http://www.hancom.co.kr/hwpml/2011/app"'
    ' xmlns:config="urn:oasis:names:tc:opendocument:xmlns:config:1.0">'
    '<ha:CaretPosition listIDRef="0" paraIDRef="0" pos="0"/>'
    "</ha:HWPApplicationSetting>"
)


def write_hwpx(path: Path, doc_title: str, paragraphs: list[Paragraph]) -> None:
    """문단 목록을 HWPX 파일로 저장한다.

    Args:
        path: 저장할 `.hwpx` 경로. 상위 디렉터리는 호출자가 준비한다.
        doc_title: 문서 속성에 기록할 제목.
        paragraphs: (스타일 이름, 런 목록) 문단 목록. 스타일 이름은 STYLES의 키다.
    """

    # mimetype은 압축하지 않은 채 맨 앞에 와야 한다. 이 위치로 파일 형식을 판별한다.
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            zipfile.ZipInfo("mimetype"),
            "application/hwp+zip",
            compress_type=zipfile.ZIP_STORED,
        )
        archive.writestr("version.xml", VERSION_XML)
        archive.writestr("settings.xml", SETTINGS_XML)
        archive.writestr("META-INF/container.xml", CONTAINER_XML)
        archive.writestr("META-INF/manifest.xml", MANIFEST_XML)
        archive.writestr("Contents/content.hpf", _content_hpf_xml(doc_title))
        archive.writestr("Contents/header.xml", _header_xml())
        archive.writestr("Contents/section0.xml", _section_xml(paragraphs))
        archive.writestr("Preview/PrvText.txt", _preview_text(paragraphs))

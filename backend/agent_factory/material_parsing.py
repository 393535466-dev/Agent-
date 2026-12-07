"""Bounded, isolated local extraction of untrusted project materials."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
import zipfile
from typing import Literal

from pydantic import BaseModel, Field

MAX_INPUT = 25 * 1024 * 1024
MAX_ENTRIES = 500
MAX_EXPANDED = 100 * 1024 * 1024
MAX_SOURCE = 1024 * 1024
MAX_TEXT = 3 * 1024 * 1024
CHUNK = 6000
SECRET_PATTERN = re.compile(r'(?i)(\b(?:sk-[A-Za-z0-9_-]{16,}|(?:api[_-]?key|access[_-]?token|password|secret)\s*[=:]\s*["\']?)[^\s"\']{8,})')
SENSITIVE_FILENAME = re.compile(r'(?:^|[-_.])(?:credentials?|secrets?|service[-_]?account)(?:[-_.]|$)', re.IGNORECASE)
AWS_ACCESS_KEY = re.compile(r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b')
PRIVATE_KEY_BEGIN = re.compile(r'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----', re.IGNORECASE)
PRIVATE_KEY_END = re.compile(r'-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----', re.IGNORECASE)
PRIVATE_KEY_BLOCK = re.compile(r'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----.*?-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----', re.IGNORECASE | re.DOTALL)
CREDENTIAL_FIELD = re.compile(r"""(?i)["']?[A-Za-z0-9_.-]*(?:private_key|api_key|password|secret|token|access_key)[A-Za-z0-9_.-]*["']?\s*[:=]\s*(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,}]+)""")
TEXT_EXTENSIONS = {'.py', '.js', '.jsx', '.ts', '.tsx', '.json', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.md', '.txt', '.html', '.css', '.scss', '.sql', '.sh', '.go', '.rs', '.java', '.kt', '.swift', '.vue', '.xml', '.csv', '.mermaid'}
SKIP_DIRS = {'.aws', '.ssh', '.git', '.hg', '.svn', 'node_modules', 'vendor', '.venv', 'venv', '__pycache__', 'dist', 'build', '.next', 'coverage'}
SKIP_NAMES = {'.env', 'id_rsa', 'id_ed25519', '.ds_store', '.npmrc', '.pypirc', 'credentials.json', 'service-account.json', 'service_account.json'}
SKIP_SUFFIXES = {'.pem', '.key', '.p12', '.pfx', '.crt', '.zip', '.gz', '.tar', '.7z', '.rar'}


class MaterialParseError(ValueError):
    """An archive violates the material security boundaries."""


class SourceSegment(BaseModel):
    id: str
    path: str
    locator: str
    text: str
    kind: str = 'text'
    material_id: str = ''
    filename: str = ''


class SkippedEntry(BaseModel):
    path: str
    reason: str


class ParseResult(BaseModel):
    status: Literal['ready', 'partial', 'needs_ocr', 'failed']
    segments: list[SourceSegment] = Field(default_factory=list)
    skipped: list[SkippedEntry] = Field(default_factory=list)
    missing_locations: list[str] = Field(default_factory=list)
    message: str = ''
    visual_warning: bool = False


def _clean(text: str) -> str:
    text = text.replace('\x00', '')
    text = PRIVATE_KEY_BLOCK.sub(lambda match: '[已隐藏私钥]' + '\n' * match.group(0).count('\n'), text)
    unfinished = PRIVATE_KEY_BEGIN.search(text)
    if unfinished:
        tail = text[unfinished.start():]
        text = text[:unfinished.start()] + '[已隐藏未闭合私钥]' + '\n' * tail.count('\n')
    end_only = PRIVATE_KEY_END.search(text)
    if end_only:
        prefix = text[:end_only.end()]
        text = '[已隐藏私钥片段]' + '\n' * prefix.count('\n') + text[end_only.end():]
    text = CREDENTIAL_FIELD.sub('[已隐藏可能的凭据]', text)
    return AWS_ACCESS_KEY.sub('[已隐藏可能的凭据]', SECRET_PATTERN.sub('[已隐藏可能的凭据]', text))


def _clean_part(text: str, private_open: bool) -> tuple[str, bool]:
    if private_open:
        end = PRIVATE_KEY_END.search(text)
        if not end:
            return '[已隐藏私钥片段]', True
        text = '[已隐藏私钥片段]' + text[end.end():]
        private_open = False
    cursor = 0
    while match := PRIVATE_KEY_BEGIN.search(text, cursor):
        end = PRIVATE_KEY_END.search(text, match.end())
        if not end:
            private_open = True
            break
        cursor = end.end()
    return _clean(text), private_open


def _segment(path: str, locator: str, text: str, kind: str = 'text') -> SourceSegment:
    text = _clean(text).strip()
    digest = hashlib.sha256((path + '\0' + locator + '\0' + text).encode()).hexdigest()[:32]
    return SourceSegment(id=digest, path=path, locator=locator, text=text, kind=kind)


def _decode(data: bytes) -> str:
    if b'\0' in data:
        raise ValueError('文件看起来是二进制内容。')
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError('无法识别文本编码。')


def _line_segments(path: str, text: str, kind: str = 'text') -> list[SourceSegment]:
    segments: list[SourceSegment] = []
    text = _clean(text)
    lines = text.splitlines()
    start, batch, size = 1, [], 0
    for number, line in enumerate(lines, 1):
        if batch and size + len(line) + 1 > CHUNK:
            segments.append(_segment(path, f'第 {start}-{number - 1} 行', '\n'.join(batch), kind))
            start, batch, size = number, [], 0
        if len(line) > CHUNK:
            for index in range(0, len(line), CHUNK):
                segments.append(_segment(path, f'第 {number} 行（片段 {index // CHUNK + 1}）', line[index:index + CHUNK], kind))
            start = number + 1
        else:
            batch.append(line)
            size += len(line) + 1
    if batch:
        segments.append(_segment(path, f'第 {start}-{len(lines)} 行', '\n'.join(batch), kind))
    return [segment for segment in segments if segment.text]


def _validate_zip(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    infos = archive.infolist()
    if len(infos) > MAX_ENTRIES or sum(i.file_size for i in infos) > MAX_EXPANDED:
        raise MaterialParseError('压缩包条目数或解压总量超过限制。')
    seen = set()
    for info in infos:
        name = info.filename
        path = PurePosixPath(name)
        mode = info.external_attr >> 16
        if ('\\' in name or name.startswith('/') or any(part in ('.', '..') for part in path.parts)
                or (path.parts and ':' in path.parts[0]) or '\x00' in name):
            raise MaterialParseError('压缩包包含不安全的路径。')
        if name in seen or stat.S_ISLNK(mode):
            raise MaterialParseError('压缩包包含重复路径或符号链接。')
        seen.add(name)
        if info.flag_bits & 1:
            raise MaterialParseError('不支持加密压缩包。')
        if info.file_size > 1024 * 1024 and info.file_size > max(info.compress_size, 1) * 200:
            raise MaterialParseError('压缩包的压缩比例异常。')
    return infos


def _parse_zip(content: bytes) -> ParseResult:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        infos = _validate_zip(archive)
        result = ParseResult(status='ready')
        total_text = 0
        for info in infos:
            if info.is_dir():
                continue
            path = PurePosixPath(info.filename)
            lower_name = path.name.lower()
            suffix = path.suffix.lower()
            if (any(part.lower() in SKIP_DIRS for part in path.parts[:-1])
                    or lower_name in SKIP_NAMES or SENSITIVE_FILENAME.search(lower_name)
                    or lower_name.startswith('.env.') and lower_name != '.env.example'
                    or suffix in SKIP_SUFFIXES):
                result.skipped.append(SkippedEntry(path=info.filename, reason='已排除凭据、依赖或压缩文件'))
                continue
            if suffix not in TEXT_EXTENSIONS and lower_name not in {'readme', 'dockerfile', '.env.example'}:
                result.skipped.append(SkippedEntry(path=info.filename, reason='非支持的源码或文本类型'))
                continue
            if info.file_size > MAX_SOURCE:
                result.skipped.append(SkippedEntry(path=info.filename, reason='单个源码文件超过 1 MiB'))
                result.missing_locations.append(info.filename)
                result.status = 'partial'
                continue
            if total_text + info.file_size > MAX_TEXT:
                result.skipped.append(SkippedEntry(path=info.filename, reason='达到本地解析文本上限'))
                result.missing_locations.append(info.filename)
                result.status = 'partial'
                continue
            try:
                data = archive.read(info)
                text = _decode(data)
            except (ValueError, UnicodeError, RuntimeError):
                result.skipped.append(SkippedEntry(path=info.filename, reason='无法解码为文本'))
                result.missing_locations.append(info.filename)
                result.status = 'partial'
                continue
            if PRIVATE_KEY_BEGIN.search(text):
                result.skipped.append(SkippedEntry(path=info.filename, reason='包含私钥，已排除'))
                continue
            total_text += len(data)
            result.segments.extend(_line_segments(info.filename, text, 'text' if suffix in {'.md', '.txt'} or lower_name == 'readme' else 'source_code'))
        if not result.segments and result.status == 'ready':
            result.status, result.message = 'failed', '没有找到可分析的文本文件。'
        elif result.status == 'partial':
            result.message = '部分源码未处理，请缩小上传范围或补充描述。'
        return result


def _parse_pdf(filename: str, content: bytes) -> ParseResult:
    from pypdf import PdfReader
    if not content.startswith(b'%PDF-'):
        return ParseResult(status='failed', message='文件不是有效的 PDF。')
    reader = PdfReader(io.BytesIO(content), strict=False)
    if reader.is_encrypted:
        return ParseResult(status='failed', message='PDF 已加密，请先移除密码。')
    result = ParseResult(status='ready', visual_warning=True, message='本地解析不识别流程图中的图像内容。')
    total = 0
    private_open = False
    for index, page in enumerate(reader.pages, 1):
        locator = f'第 {index} 页'
        text = page.extract_text() or ''
        if not text.strip():
            result.missing_locations.append(locator)
            continue
        if total + len(text) > MAX_TEXT:
            result.missing_locations.append(locator)
            continue
        total += len(text)
        text, private_open = _clean_part(text, private_open)
        for part in range(0, len(text), CHUNK):
            location = locator if len(text) <= CHUNK else f'{locator}（片段 {part // CHUNK + 1}）'
            result.segments.append(_segment(filename, location, text[part:part + CHUNK]))
    if result.missing_locations:
        result.status = 'partial' if result.segments else 'needs_ocr'
        result.message = '部分页面没有可提取的文字或超过本地处理上限，可选择在线识别或补充说明。'
    elif not result.segments:
        result.status, result.message = 'failed', 'PDF 没有可分析的页面。'
    return result


def _parse_docx(filename: str, content: bytes) -> ParseResult:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        _validate_zip(archive)
        visual_warning = any(item.filename.startswith('word/media/') for item in archive.infolist())
    document = Document(io.BytesIO(content))
    result = ParseResult(status='ready', visual_warning=visual_warning)
    paragraph, table, total = 0, 0, 0
    private_open = False
    for item in document.iter_inner_content():
        if isinstance(item, Paragraph):
            paragraph += 1
            location, text = f'第 {paragraph} 个段落', item.text
        elif isinstance(item, Table):
            table += 1
            location = f'第 {table} 个表格'
            text = '\n'.join(' | '.join(cell.text for cell in row.cells) for row in item.rows)
        else:
            continue
        if not text.strip():
            continue
        if total + len(text) > MAX_TEXT:
            result.missing_locations.append(location)
            continue
        total += len(text)
        text, private_open = _clean_part(text, private_open)
        for part in range(0, len(text), CHUNK):
            loc = location if len(text) <= CHUNK else f'{location}（片段 {part // CHUNK + 1}）'
            result.segments.append(_segment(filename, loc, text[part:part + CHUNK]))
    if result.missing_locations:
        result.status, result.message = 'partial', '部分段落或表格超过本地处理上限。'
    elif not result.segments:
        result.status, result.message = 'failed', 'Word 文档没有可提取的文字。'
    elif visual_warning:
        result.message = '文档包含图片，本地解析不会识别图片内容。'
    return result


def _parse_doc(filename: str, content: bytes) -> ParseResult:
    if not content.startswith(bytes.fromhex('d0cf11e0a1b11ae1')):
        return ParseResult(status='failed', message='文件不是有效的旧版 Word 文档。')
    tool = Path('/usr/bin/textutil')
    if not tool.exists():
        return ParseResult(status='failed', message='当前环境缺少旧版 Word 解析工具，请转换为 DOCX。')
    with tempfile.TemporaryDirectory(prefix='agent-material-') as directory:
        path = Path(directory) / 'input.doc'
        path.write_bytes(content)
        process = subprocess.run([str(tool), '-convert', 'txt', '-stdout', '-noload', '-nostore', str(path)],
                                 capture_output=True, timeout=15, check=False)
        if process.returncode:
            return ParseResult(status='failed', message='旧版 Word 文档无法解析，请转换为 DOCX。')
        text = _decode(process.stdout)
        if len(text) > MAX_TEXT:
            return ParseResult(status='partial', segments=_line_segments(filename, text[:MAX_TEXT]),
                               missing_locations=['文档后续内容'], message='部分文档超过本地处理上限。')
        segments = _line_segments(filename, text)
        return ParseResult(status='ready' if segments else 'failed', segments=segments,
                           message='' if segments else '文档没有可提取的文字。')


def _parse(filename: str, content: bytes) -> ParseResult:
    suffix = Path(filename).suffix.lower()
    if suffix == '.pdf':
        return _parse_pdf(filename, content)
    if suffix == '.docx':
        return _parse_docx(filename, content)
    if suffix == '.doc':
        return _parse_doc(filename, content)
    if suffix == '.zip':
        return _parse_zip(content)
    if suffix in {'.txt', '.md'}:
        text = _decode(content)
        partial = len(text) > MAX_TEXT
        segments = _line_segments(filename, text[:MAX_TEXT])
        return ParseResult(status='partial' if partial else ('ready' if segments else 'failed'), segments=segments,
                           missing_locations=['后续文本'] if partial else [],
                           message='部分文本超过本地处理上限。' if partial else ('' if segments else '文件没有可分析的文字。'))
    return ParseResult(status='failed', message='不支持该文件类型。')


def parse_material(filename: str, content: bytes) -> ParseResult:
    """Parse in a short-lived process with no inherited API credentials."""
    if len(content) > MAX_INPUT:
        raise MaterialParseError('文件超过 25 MiB 限制。')
    environment = {k: v for k, v in os.environ.items()
                   if not any(word in k.upper() for word in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD', 'CREDENTIAL'))}
    try:
        bootstrap = ("import sys; sys.path.insert(0, sys.argv[1]); "
                     "from agent_factory.material_parsing import _worker; _worker(sys.argv[2])")
        package_root = str(Path(__file__).resolve().parent.parent)
        process = subprocess.run([sys.executable, '-I', '-c', bootstrap, package_root, filename],
                                 input=content, capture_output=True, timeout=35, env=environment, check=False)
    except subprocess.TimeoutExpired:
        return ParseResult(status='failed', message='本地解析超时，请缩小文件范围或转换格式。')
    if process.returncode != 0:
        return ParseResult(status='failed', message='本地解析进程失败，请检查文件格式。')
    try:
        payload = json.loads(process.stdout)
        if 'security_error' in payload:
            raise MaterialParseError(payload['security_error'])
        return ParseResult.model_validate(payload)
    except (json.JSONDecodeError, KeyError):
        return ParseResult(status='failed', message='本地解析结果无效。')


def _worker(filename: str) -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (25, 25))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    except (ImportError, OSError, ValueError):
        pass
    try:
        content = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(content) > MAX_INPUT:
            raise MaterialParseError('文件超过 25 MiB 限制。')
        payload = _parse(filename, content).model_dump()
    except MaterialParseError as error:
        payload = {'security_error': str(error)}
    except Exception:
        payload = ParseResult(status='failed', message='文件损坏或无法解析，请检查格式。').model_dump()
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--worker':
    _worker(sys.argv[2])

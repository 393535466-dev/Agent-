import io
import stat
import zipfile

import pytest


def tiny_pdf(text="Goal: produce a report"):
    stream = f"BT /F1 12 Tf 25 120 Td ({text}) Tj ET".encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"]
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data)); data.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]: data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


def test_pdf_word_and_text_have_traceable_locations():
    from agent_factory.material_parsing import parse_material
    from docx import Document

    pdf = parse_material("requirements.pdf", tiny_pdf())
    assert pdf.status == "ready" and "produce a report" in pdf.segments[0].text
    assert pdf.segments[0].locator == "第 1 页"
    document = Document(); document.add_paragraph("Target: product manager")
    table = document.add_table(rows=1, cols=2); table.cell(0, 0).text = "Input"; table.cell(0, 1).text = "Feedback"
    data = io.BytesIO(); document.save(data)
    word = parse_material("requirements.docx", data.getvalue())
    assert any("product manager" in item.text and "段落" in item.locator for item in word.segments)
    assert any("Feedback" in item.text and "表格" in item.locator for item in word.segments)
    text = parse_material("notes.md", b"one\ntwo\nthree")
    assert text.segments[0].locator == "第 1-3 行"


def test_zip_safety_and_secret_exclusion():
    from agent_factory.material_parsing import MaterialParseError, parse_material

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("src/main.py", "print('hello')\n")
        archive.writestr(".env", "API_KEY=secret")
        archive.writestr("node_modules/pkg/index.js", "dependency")
    result = parse_material("project.zip", data.getvalue())
    assert any(item.path == "src/main.py" and "第 1" in item.locator for item in result.segments)
    assert all("secret" not in item.text for item in result.segments)
    assert any(item.path == ".env" for item in result.skipped)

    for name, mode in [("../escape.py", None), ("link.py", stat.S_IFLNK | 0o777)]:
        malicious = io.BytesIO()
        with zipfile.ZipFile(malicious, "w") as archive:
            entry = zipfile.ZipInfo(name)
            if mode: entry.external_attr = mode << 16
            archive.writestr(entry, "outside")
        with pytest.raises(MaterialParseError):
            parse_material("project.zip", malicious.getvalue())


def test_scan_and_broken_documents_report_incomplete():
    from agent_factory.material_parsing import parse_material
    from pypdf import PdfWriter

    writer = PdfWriter(); writer.add_blank_page(width=300, height=200)
    data = io.BytesIO(); writer.write(data)
    scan = parse_material("scan.pdf", data.getvalue())
    assert scan.status == "needs_ocr" and scan.missing_locations == ["第 1 页"]
    broken = parse_material("broken.pdf", b"not a PDF")
    assert broken.status == "failed" and broken.message


def test_encrypted_pdf_and_archive_entry_limits_are_explicit():
    from agent_factory.material_parsing import MaterialParseError, parse_material
    from pypdf import PdfWriter

    writer = PdfWriter(); writer.add_blank_page(width=100, height=100); writer.encrypt("password")
    pdf = io.BytesIO(); writer.write(pdf)
    result = parse_material("locked.pdf", pdf.getvalue())
    assert result.status == "failed" and "加密" in result.message
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as output:
        for index in range(501):
            output.writestr(f"{index}.txt", "x")
    with pytest.raises(MaterialParseError):
        parse_material("many.zip", archive.getvalue())


def test_credentials_in_source_are_redacted_before_analysis():
    from agent_factory.material_parsing import parse_material

    result = parse_material("notes.txt", b"api_key=example-secret-value\n")
    assert result.status == "ready"
    assert "example-secret-value" not in result.segments[0].text


def test_parser_worker_uses_the_exported_project_package(tmp_path):
    import os, shutil, subprocess, sys
    from pathlib import Path
    import agent_factory.material_parsing as parsing
    package = tmp_path / "backend" / "agent_factory"; package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    source = Path(parsing.__file__).read_text().replace("return data.decode(encoding)", "return data.decode(encoding) + '\\nEXPORTED_COPY'")
    (package / "material_parsing.py").write_text(source)
    script = "import sys; sys.path.insert(0,sys.argv[1]); from agent_factory.material_parsing import parse_material; print(parse_material('a.txt', b'hello').segments[0].text)"
    env = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
    result = subprocess.run([sys.executable, '-I', '-c', script, str(package.parent)], capture_output=True, text=True, env=env, timeout=10)
    assert result.returncode == 0 and 'EXPORTED_COPY' in result.stdout


def test_encrypted_zip_and_excess_expansion_are_rejected():
    import struct
    from agent_factory.material_parsing import MaterialParseError, parse_material
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('source.py', 'print(1)')
    for modification in ('encrypted', 'expanded'):
        content = bytearray(data.getvalue())
        local = content.index(b'PK\x03\x04'); central = content.index(b'PK\x01\x02')
        if modification == 'encrypted':
            struct.pack_into('<H', content, local + 6, 1)
            struct.pack_into('<H', content, central + 8, 1)
        else:
            struct.pack_into('<I', content, central + 24, 101 * 1024 * 1024)
        with pytest.raises(MaterialParseError):
            parse_material('project.zip', bytes(content))


def test_legacy_word_conversion_on_macos(tmp_path):
    import subprocess, sys
    from agent_factory.material_parsing import parse_material
    if sys.platform != 'darwin':
        pytest.skip('legacy .doc conversion is provided by macOS textutil')
    text = tmp_path / 'source.txt'; text.write_text('Goal: create a report', encoding='utf-8')
    document = tmp_path / 'source.doc'
    subprocess.run(['/usr/bin/textutil', '-convert', 'doc', '-output', str(document), str(text)], check=True, timeout=15)
    result = parse_material('source.doc', document.read_bytes())
    assert result.status == 'ready' and 'create a report' in result.segments[0].text


def test_service_account_and_embedded_private_key_never_reach_segments():
    from agent_factory.material_parsing import parse_material
    private = '-----BEGIN PRIVATE KEY-----\\nFAKE_TEST_PRIVATE_MATERIAL\\n-----END PRIVATE KEY-----'
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('service-account.json', '{"type":"service_account","private_key":"' + private + '"}')
        archive.writestr('config/data.json', '{"private_key":"' + private + '"}')
        archive.writestr('src/app.py', 'print("hello")')
    result = parse_material('source.zip', data.getvalue())
    assert result.status == 'ready'
    assert all('FAKE_TEST_PRIVATE_MATERIAL' not in segment.text for segment in result.segments)
    assert {'service-account.json', 'config/data.json'} <= {entry.path for entry in result.skipped}
    standalone = parse_material('notes.txt', private.replace('\\n', '\n').encode())
    assert all('FAKE_TEST_PRIVATE_MATERIAL' not in segment.text for segment in standalone.segments)


def test_undecodable_supported_source_is_reported_incomplete():
    from agent_factory.material_parsing import parse_material
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('README.md', 'A readable overview')
        archive.writestr('src/requirements.md', b'Important\x00hidden')
    result = parse_material('project.zip', data.getvalue())
    assert result.status == 'partial'
    assert 'src/requirements.md' in result.missing_locations


def test_zip_source_code_is_labeled_as_existing_implementation():
    from agent_factory.material_parsing import parse_material
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('src/app.py', 'print("hello")')
        archive.writestr('requirements.md', '目标是输出报告')
    result = parse_material('source.zip', data.getvalue())
    assert next(item for item in result.segments if item.path == 'src/app.py').kind == 'source_code'
    assert next(item for item in result.segments if item.path == 'requirements.md').kind == 'text'


def test_unclosed_private_key_is_not_sent_for_analysis():
    from agent_factory.material_parsing import parse_material
    text = b'Useful heading\n-----BEGIN PRIVATE KEY-----\nFAKE_UNCLOSED_PRIVATE_MATERIAL'
    result = parse_material('notes.txt', text)
    assert all('FAKE_UNCLOSED_PRIVATE_MATERIAL' not in segment.text for segment in result.segments)


def test_private_key_across_word_paragraphs_is_not_sent():
    from agent_factory.material_parsing import parse_material
    from docx import Document
    doc = Document(); doc.add_paragraph('-----BEGIN PRIVATE KEY-----'); doc.add_paragraph('FAKE_SPLIT_PRIVATE_MATERIAL'); doc.add_paragraph('-----END PRIVATE KEY-----'); doc.add_paragraph('正常需求')
    data = io.BytesIO(); doc.save(data)
    result = parse_material('notes.docx', data.getvalue())
    assert all('FAKE_SPLIT_PRIVATE_MATERIAL' not in item.text for item in result.segments)
    assert any('正常需求' in item.text for item in result.segments)


def test_aws_credentials_are_excluded_or_redacted():
    from agent_factory.material_parsing import parse_material
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('config/aws-credentials.json', '{"aws_access_key_id":"FAKE_ACCESS_ID_123456","aws_secret_access_key":"FAKE_AWS_SECRET_123456789"}')
        archive.writestr('config/settings.json', '{"aws_secret_access_key":"FAKE_AWS_SECRET_987654321","region":"example"}')
        archive.writestr('README.md', '正常项目介绍')
    result = parse_material('source.zip', data.getvalue())
    assert any(entry.path == 'config/aws-credentials.json' for entry in result.skipped)
    assert all('FAKE_AWS_SECRET' not in segment.text and 'FAKE_ACCESS_ID' not in segment.text for segment in result.segments)


def test_zip_configuration_is_existing_implementation_not_confirmed_goal():
    from agent_factory.material_parsing import parse_material
    data=io.BytesIO()
    with zipfile.ZipFile(data,'w') as archive:
        archive.writestr('config/settings.json', '{"auto_publish":true}')
        archive.writestr('config/settings.yml', 'auto_publish: true')
    result=parse_material('project.zip',data.getvalue())
    assert result.segments and all(segment.kind == 'source_code' for segment in result.segments)


def test_sensitive_names_and_provider_tokens_are_filtered_for_all_text_formats():
    from agent_factory.material_parsing import parse_material
    data=io.BytesIO()
    with zipfile.ZipFile(data,'w') as archive:
        archive.writestr('config/secrets.toml','github_token = "FAKE_GH_PRIVATE_TOKEN_1234567890"')
        archive.writestr('config/credentials.cfg','token = "FAKE_OTHER_TOKEN_1234567890"')
        archive.writestr('config/app.toml','github_token = "FAKE_APP_TOKEN_1234567890"')
        archive.writestr('README.md','正常介绍')
    result=parse_material('project.zip',data.getvalue())
    assert {'config/secrets.toml','config/credentials.cfg'} <= {item.path for item in result.skipped}
    assert all('FAKE_' not in item.text for item in result.segments)

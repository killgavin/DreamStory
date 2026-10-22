import json

import pytest

from app.core.pipeline import JobStore
from app.core.request_router import RequestRouter
from app.imports.text_source import ImportErrorDetail, read_txt
from app.models import JobRequest, ProcessingMode, SourceType


@pytest.mark.parametrize("payload", ["繁體中文故事".encode("utf-8"), b"\xef\xbb\xbf" + "繁體中文故事".encode("utf-8")])
def test_utf8_and_utf8_bom_txt_import_and_route(tmp_path, payload):
    source = tmp_path / "故事.txt"
    source.write_bytes(payload)
    assert read_txt(source) == "繁體中文故事"
    request = JobRequest(
        SourceType.TXT, ProcessingMode.DIRECT, "", source_path=str(source), rights_confirmed=True
    )
    manifest = JobStore(tmp_path / "jobs", reserve_bytes=0).create_job(request)
    route = RequestRouter().route(manifest.request)
    assert route.text == "繁體中文故事"
    assert not route.invokes_llm


def test_malformed_utf8_is_rejected_without_replacement(tmp_path):
    source = tmp_path / "invalid.txt"
    source.write_bytes(b"valid\xfftext")
    with pytest.raises(ImportErrorDetail):
        read_txt(source)


def test_import_requires_rights_confirmation_and_restores_after_reload(tmp_path):
    request = JobRequest(SourceType.PASTE, ProcessingMode.DIRECT, "原文", rights_confirmed=False)
    store = JobStore(tmp_path / "jobs", reserve_bytes=0)
    with pytest.raises(ValueError, match="rights"):
        store.create_job(request)
    confirmed = JobRequest(SourceType.PASTE, ProcessingMode.POLISH, "原文", rights_confirmed=True)
    manifest = store.create_job(confirmed)
    restored = store.load(manifest.job_id)
    assert restored.request.rights_confirmed
    assert store.restore_source(restored) == "原文"

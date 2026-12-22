from app.core.request_router import RequestRouter
from app.models import JobRequest, ProcessingMode, SourceType


def test_direct_route_never_invokes_llm_and_preserves_text():
    request = JobRequest(SourceType.PASTE, ProcessingMode.DIRECT, "原文", rights_confirmed=True)
    router = RequestRouter()
    route = router.route(request)
    assert route.text == "原文"
    assert route.invokes_llm is False


def test_route_marks_polish_and_generate_as_invoking_llm():
    router = RequestRouter()
    polish_request = JobRequest(SourceType.PASTE, ProcessingMode.POLISH, "原文", rights_confirmed=True)
    generate_request = JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "主題")
    polish_route = router.route(polish_request)
    generate_route = router.route(generate_request)
    assert polish_route.processing_mode is ProcessingMode.POLISH
    assert polish_route.invokes_llm is True
    assert generate_route.processing_mode is ProcessingMode.GENERATE
    assert generate_route.invokes_llm is True

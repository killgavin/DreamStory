from app.core.request_router import RequestRouter
from app.models import JobRequest, ProcessingMode, SourceType


def test_direct_route_never_invokes_llm_and_preserves_text():
    request = JobRequest(SourceType.PASTE, ProcessingMode.DIRECT, "原文", rights_confirmed=True)
    router = RequestRouter()
    route = router.route(request)
    assert route.text == "原文"
    assert route.invokes_llm is False


def test_dispatch_selects_direct_polish_and_generate_callbacks():
    router = RequestRouter()
    routes = []

    def capture(label):
        return lambda route: routes.append((label, route)) or label

    direct_request = JobRequest(SourceType.PASTE, ProcessingMode.DIRECT, "原文", rights_confirmed=True)
    polish_request = JobRequest(SourceType.PASTE, ProcessingMode.POLISH, "原文", rights_confirmed=True)
    generate_request = JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "主題")
    callbacks = dict(direct=capture("direct"), polish=capture("polish"), generate=capture("generate"))
    assert router.dispatch(direct_request, **callbacks) == "direct"
    assert router.dispatch(polish_request, **callbacks) == "polish"
    assert router.dispatch(generate_request, **callbacks) == "generate"
    assert [item[0] for item in routes] == ["direct", "polish", "generate"]
    assert routes[0][1].invokes_llm is False
    assert routes[1][1].invokes_llm is True
    assert routes[2][1].invokes_llm is True

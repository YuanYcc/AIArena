"""模拟两个模型供应商响应，测试隔离的会话和费用字段。"""
import httpx
import pytest

from arena import generation


@pytest.mark.asyncio
async def test_phase4_provider_contracts_and_outage():
    requested=[]
    def handler(request):
        requested.append(request)
        if request.url.host=="down.example":
            return httpx.Response(503,json={"error":"temporary"})
        if request.url.path.endswith("/messages"):
            assert request.headers["x-api-key"]=="test-anthropic"
            return httpx.Response(200,json={"content":[{"type":"text","text":"// A"}],
                                          "usage":{"input_tokens":9,"output_tokens":4}})
        assert request.headers["authorization"]=="Bearer test-openai"
        return httpx.Response(200,json={"choices":[{"message":{"content":"// B"}}],
                                       "usage":{"prompt_tokens":3,"completion_tokens":5}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        a={"url":"https://anthropic.example","kind":"anthropic","key":"test-anthropic"}
        b={"url":"https://openai.example","kind":"openai","key":"test-openai"}
        with pytest.raises(httpx.HTTPStatusError):
            await generation.provider_call(client,{**a,"url":"https://down.example"},"A","任务",128,2)
        assert await generation.provider_call(client,a,"A","任务",128,2)==("// A",9,4)
        assert await generation.provider_call(client,b,"B","任务",128,2)==("// B",3,5)
    assert len(requested)==3


@pytest.mark.asyncio
async def test_vertex_adapters_use_google_endpoints_and_preserve_usage(monkeypatch):
    from arena import vertex

    monkeypatch.setattr(vertex,"header",lambda:{"Authorization":"Bearer mock-adc"})
    requests=[]

    def handler(req):
        import json
        assert req.headers["Authorization"]=="Bearer mock-adc"
        payload=json.loads(req.content)
        requests.append((req.url.host,req.url.path))
        if req.url.path.endswith(":rawPredict"):
            assert payload["anthropic_version"]=="vertex-2023-10-16"
            assert payload["max_tokens"]==256
            return httpx.Response(200,json={"content":[{"type":"text","text":"// Claude"}],
                                            "usage":{"input_tokens":31,"output_tokens":9}})
        assert payload["generationConfig"]["maxOutputTokens"]==512
        assert payload["systemInstruction"]["parts"][0]["text"]
        return httpx.Response(200,json={"candidates":[{"content":{"parts":[{"text":"private","thought":True},
                                      {"text":"// Gemini"}]}}],
                                      "usageMetadata":{"promptTokenCount":32,"candidatesTokenCount":10,"thoughtsTokenCount":4}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        claude={"kind":"vertex_claude","project":"project-sample","location":"global"}
        gemini={"kind":"vertex_gemini","project":"project-sample","location":"us-west1"}
        assert await generation.provider_call(client,claude,"claude-sonnet-4@20250514","task",256,3)==("// Claude",31,9)
        assert await generation.provider_call(client,gemini,"gemini-2.5-flash","task",512,3)==("// Gemini",32,14)
    assert requests==[
        ("aiplatform.googleapis.com","/v1/projects/project-sample/locations/global/publishers/anthropic/models/claude-sonnet-4@20250514:rawPredict"),
        ("us-west1-aiplatform.googleapis.com","/v1/projects/project-sample/locations/us-west1/publishers/google/models/gemini-2.5-flash:generateContent"),
    ]

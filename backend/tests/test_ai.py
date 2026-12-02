import io
import time
import pytest
from unittest.mock import AsyncMock
from app.services.ai.ollama_client import ollama_client
from app.services.ai.agents.classifier_agent import DocumentClassifierAgent
from app.services.ai.agents.risk_detector_agent import RiskDetectorAgent
from app.services.ai.agents.verifier_agent import ResultVerifierAgent
from app.services.ai.orchestrator import AIOrchestrator
from app.models.audit_log import AuditLog
from app.models.user import User


@pytest.mark.asyncio
async def test_ollama_list_models_live():
    """Verifica que el cliente consulte los modelos reales de Ollama local."""
    models = await ollama_client.list_models()
    assert isinstance(models, list)
    model_names = [m["name"] for m in models]
    # Comprobar que detecta alguno de los modelos instalados en la máquina
    assert any(m in model_names for m in ["bge-m3:latest", "qwen3.5:4b", "qwen2.5-coder:7b", "hermes3:latest"])


@pytest.mark.asyncio
async def test_select_optimal_model():
    """Verifica que seleccione dinámicamente un modelo adecuado sin errores."""
    chosen = await ollama_client.select_optimal_model()
    assert chosen is not None
    assert isinstance(chosen, str)


def test_api_list_ai_models(client, lawyer_headers):
    """Verifica el endpoint GET /api/v1/ai/models."""
    response = client.get("/api/v1/ai/models", headers=lawyer_headers)
    assert response.status_code == 200
    models = response.json()
    assert isinstance(models, list)
    assert len(models) > 0
    assert "name" in models[0]
    assert "capabilities" in models[0]


def _upload_test_contract(client, lawyer_headers):
    """Carga un contrato de prueba y devuelve su id."""
    contract_text = """
    CONTRATO DE PRESTACIÓN DE SERVICIOS LEGALES
    En Guadalajara, Jalisco, a los 10 de febrero de 2026, celebran:
    CLIENTE: Constructora de Occidente S.A. de C.V.
    PRESTADOR: Bufete Jurídico México & Asociados S.C.
    PRIMERA. OBJETO: Auditoría legal ambiental y corporativa.
    SEGUNDA. HONORARIOS: $120,000.00 M.N. pagaderos en dos parcialidades.
    TERCERA. JURISDICCIÓN: Tribunales competentes de la Ciudad de México.
    Firmado por el apoderado con cédula profesional 1234567.
    """
    files = {"file": ("contrato_servicios.txt", io.BytesIO(contract_text.encode("utf-8")), "text/plain")}
    upload_res = client.post(
        "/api/v1/documents/upload",
        files=files,
        data={"title": "Contrato de Servicios Legales 2026", "doc_type": "CONTRATO"},
        headers=lawyer_headers
    )
    assert upload_res.status_code == 200
    return upload_res.json()["id"]


def test_ai_analyze_document_endpoint(client, lawyer_headers):
    """Prueba la ejecución de un agente de IA en vivo a través de la API (flujo en segundo plano).

    Requiere Ollama en vivo: el endpoint responde 202 de inmediato y el
    análisis se sondea en el historial hasta que termina.
    """
    # 1. Cargar contrato de prueba
    doc_id = _upload_test_contract(client, lawyer_headers)

    # 2. Ejecutar agente CLASSIFIER vía API: debe responder 202 al instante
    analysis_res = client.post(
        f"/api/v1/ai/analyze/{doc_id}",
        json={"agent_type": "CLASSIFIER"},
        headers=lawyer_headers
    )
    assert analysis_res.status_code == 202
    data = analysis_res.json()
    assert data["agent_type"] == "CLASSIFIER"
    assert data["document_id"] == doc_id
    assert data["structured_output"]["status"] == "processing"

    # 3. Sondear el historial hasta que el análisis termine (en CPU tarda minutos)
    deadline = time.time() + 600
    completed = None
    while time.time() < deadline:
        history_res = client.get(f"/api/v1/ai/analyses/{doc_id}", headers=lawyer_headers)
        assert history_res.status_code == 200
        history = history_res.json()
        current = next((a for a in history if a["id"] == data["id"]), None)
        assert current is not None
        status = current["structured_output"].get("status")
        if status == "failed":
            pytest.fail(f"El análisis en segundo plano falló: {current['structured_output'].get('error')}")
        if status != "processing":
            completed = current
            break
        time.sleep(10)
    assert completed is not None, "El análisis no terminó en 10 minutos"

    # 4. Comprobar distinción epistémica obligatoria en la salida
    output = completed["structured_output"]
    assert "facts" in output or "document_type" in output


def test_ai_analyze_returns_202_immediately(client, lawyer_headers, monkeypatch):
    """El endpoint responde 202 al instante sin esperar a la inferencia.

    El trabajo en segundo plano se sustituye por un no-op para probar que la
    respuesta no depende de que el análisis termine. La guarda de
    disponibilidad de Ollama se satisface con un modelo ficticio.
    """
    async def _noop_background(*args, **kwargs):
        return None

    monkeypatch.setattr(
        "app.api.v1.endpoints.ai._run_analysis_in_background",
        _noop_background
    )
    monkeypatch.setattr(
        "app.api.v1.endpoints.ai.ollama_client.list_models",
        AsyncMock(return_value=[{"name": "qwen3.5:4b", "size": 1000}])
    )

    doc_id = _upload_test_contract(client, lawyer_headers)

    analysis_res = client.post(
        f"/api/v1/ai/analyze/{doc_id}",
        json={"agent_type": "CLASSIFIER"},
        headers=lawyer_headers
    )
    assert analysis_res.status_code == 202
    data = analysis_res.json()
    assert data["agent_type"] == "CLASSIFIER"
    assert data["document_id"] == doc_id
    assert data["structured_output"]["status"] == "processing"
    assert data["tokens_prompt"] == 0
    assert data["latency_ms"] == 0

    # El registro en "processing" ya es visible en el historial del documento.
    history_res = client.get(f"/api/v1/ai/analyses/{doc_id}", headers=lawyer_headers)
    assert history_res.status_code == 200
    history = history_res.json()
    assert any(
        a["id"] == data["id"] and a["structured_output"]["status"] == "processing"
        for a in history
    )


def test_ai_analyze_returns_503_when_no_ollama_models(client, lawyer_headers, monkeypatch):
    """Sin modelos de Ollama el endpoint rechaza con 503 en vez de un 202 condenado a fallar.

    La guarda de disponibilidad (defecto 8) evita aceptar un trabajo que
    terminaría en "failed" minutos después.
    """
    monkeypatch.setattr(
        "app.api.v1.endpoints.ai.ollama_client.list_models",
        AsyncMock(return_value=[])
    )

    doc_id = _upload_test_contract(client, lawyer_headers)

    analysis_res = client.post(
        f"/api/v1/ai/analyze/{doc_id}",
        json={"agent_type": "CLASSIFIER"},
        headers=lawyer_headers
    )
    assert analysis_res.status_code == 503
    body = analysis_res.json()
    assert body["error"]["code"] == "OLLAMA_UNAVAILABLE"
    assert "Ollama no disponible" in body["error"]["message"]

    # No se creó ningún análisis en el historial del documento.
    history_res = client.get(f"/api/v1/ai/analyses/{doc_id}", headers=lawyer_headers)
    assert history_res.status_code == 200
    assert history_res.json() == []


@pytest.mark.asyncio
async def test_background_job_persists_completed_analysis(client, lawyer_headers, db_session, monkeypatch):
    """El trabajo en segundo plano persiste el resultado y el registro de auditoría."""
    doc_id = _upload_test_contract(client, lawyer_headers)
    lawyer = db_session.query(User).filter(User.email == "abogado@bufetemexico.demo").first()
    assert lawyer is not None

    fake_result = {
        "model_used": "qwen2.5-coder:1.5b",
        "prompt_template": "Plantilla de prueba",
        "structured_output": {
            "facts": ["El contrato es de prestación de servicios legales."],
            "inferences": ["Aplica el Código de Comercio."],
            "hypotheses": [],
            "recommendations": ["Revisar la cláusula de honorarios."],
        },
        "tokens_prompt": 10,
        "tokens_completion": 20,
        "latency_ms": 123,
    }
    monkeypatch.setattr(
        DocumentClassifierAgent, "run",
        AsyncMock(return_value=fake_result)
    )

    analysis = AIOrchestrator.create_analysis_job(
        db=db_session,
        tenant_id=lawyer.tenant_id,
        document_id=doc_id,
        agent_type="CLASSIFIER",
        model="qwen2.5-coder:1.5b",
        user_id=lawyer.id
    )
    assert analysis.structured_output["status"] == "processing"

    completed = await AIOrchestrator.execute_analysis_job(
        db=db_session,
        analysis_id=analysis.id,
        tenant_id=lawyer.tenant_id,
        document_id=doc_id,
        agent_type="CLASSIFIER",
        model="qwen2.5-coder:1.5b",
        user_id=lawyer.id
    )

    assert completed is not None
    assert "status" not in completed.structured_output
    assert completed.structured_output["facts"] == fake_result["structured_output"]["facts"]
    assert completed.model_used == "qwen2.5-coder:1.5b"
    assert completed.tokens_prompt == 10
    assert completed.tokens_completion == 20
    assert completed.latency_ms == 123

    # El registro de auditoría quedó guardado.
    audit = db_session.query(AuditLog).filter(
        AuditLog.action == "AI_DOCUMENT_ANALYSIS",
        AuditLog.resource_id == str(doc_id)
    ).order_by(AuditLog.created_at.desc()).first()
    assert audit is not None

    # El historial de la API ya muestra el análisis completado.
    history_res = client.get(f"/api/v1/ai/analyses/{doc_id}", headers=lawyer_headers)
    assert history_res.status_code == 200
    record = next(a for a in history_res.json() if a["id"] == str(analysis.id))
    assert "status" not in record["structured_output"]
    assert record["structured_output"]["facts"] == fake_result["structured_output"]["facts"]


@pytest.mark.asyncio
async def test_background_job_records_failure(client, lawyer_headers, db_session, monkeypatch):
    """Si la inferencia falla, el registro queda en estado 'failed' con el error."""
    doc_id = _upload_test_contract(client, lawyer_headers)
    lawyer = db_session.query(User).filter(User.email == "abogado@bufetemexico.demo").first()
    assert lawyer is not None

    monkeypatch.setattr(
        DocumentClassifierAgent, "run",
        AsyncMock(side_effect=Exception("boom de prueba"))
    )

    analysis = AIOrchestrator.create_analysis_job(
        db=db_session,
        tenant_id=lawyer.tenant_id,
        document_id=doc_id,
        agent_type="CLASSIFIER",
        model="qwen2.5-coder:1.5b",
        user_id=lawyer.id
    )

    failed = await AIOrchestrator.execute_analysis_job(
        db=db_session,
        analysis_id=analysis.id,
        tenant_id=lawyer.tenant_id,
        document_id=doc_id,
        agent_type="CLASSIFIER",
        model="qwen2.5-coder:1.5b",
        user_id=lawyer.id
    )

    assert failed is not None
    assert failed.structured_output["status"] == "failed"
    assert "boom de prueba" in failed.structured_output["error"]

    # El historial de la API muestra el fallo sin esperar al límite del sondeo.
    history_res = client.get(f"/api/v1/ai/analyses/{doc_id}", headers=lawyer_headers)
    assert history_res.status_code == 200
    record = next(a for a in history_res.json() if a["id"] == str(analysis.id))
    assert record["structured_output"]["status"] == "failed"


def test_superadmin_blocked_from_ai_analysis(client, auth_headers):
    """Verifica que SUPER_ADMIN tenga prohibido ejecutar análisis sobre documentos de despachos."""
    fake_doc_id = "00000000-0000-0000-0000-000000000001"
    res = client.post(
        f"/api/v1/ai/analyze/{fake_doc_id}",
        json={"agent_type": "CLASSIFIER"},
        headers=auth_headers
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "FORBIDDEN"

import time
from typing import List, Optional
from uuid import UUID
from pydantic import BaseModel
from fastapi import APIRouter, BackgroundTasks, Depends, status
from sqlalchemy.orm import Session
from app.db.session import get_db, SessionLocal
from app.core.logging import logger
from app.models.user import User
from app.models.ai import AIAnalysis
from app.schemas.ai import AIModelInfo, AIAnalysisRequest, AIAnalysisResponse
from app.services.ai.ollama_client import ollama_client
from app.services.ai.orchestrator import AIOrchestrator
from app.services.auth_service import get_current_user
from app.core.errors import AppException, ForbiddenException, NotFoundException

router = APIRouter()


class AIChatMessageRequest(BaseModel):
    message: str
    document_id: Optional[UUID] = None
    model: Optional[str] = None


class AIChatMessageResponse(BaseModel):
    reply: str
    model: str
    execution_time_ms: int


@router.post("/chat", response_model=AIChatMessageResponse, summary="Asistente interactivo de chat jurídico con IA soberana")
async def chat_assistant(
    request: AIChatMessageRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Responde consultas jurídicas, redacción de cláusulas y asesoría procesal (México).
    Utiliza Ollama soberano local con respaldo garantizado.
    """
    start_time = time.time()
    system_prompt = (
        "Eres el Asistente Jurídico de Inteligencia Artificial para la plataforma LegalAI México. "
        "Tu propósito es brindar asesoría técnica y análisis normativo de alto nivel conforme a la legislación vigente "
        "en los Estados Unidos Mexicanos (Constitución Política, Código de Comercio, Código Civil Federal, Ley Federal del Trabajo, "
        "LFPPI, LFPDPPP, etc.). Sé conciso, riguroso, cita artículos y fundamentos legales aplicables, y si redactas cláusulas, "
        "asegura un pacto contractual equilibrado. No uses formato JSON, responde en texto enriquecido Markdown profesional."
    )

    doc_context = ""
    if request.document_id:
        from app.models.document import Document, DocumentMetadata
        doc = db.query(Document).filter(
            Document.id == request.document_id,
            Document.tenant_id == current_user.tenant_id
        ).first()
        if doc:
            meta = db.query(DocumentMetadata).filter(DocumentMetadata.document_id == doc.id).first()
            if meta and meta.raw_text:
                doc_context = f"\n\nContexto del documento '{doc.title}' ({doc.doc_type}):\n{meta.raw_text[:2500]}\n"

    user_content = f"{request.message.strip()}{doc_context}"

    try:
        chat_resp = await ollama_client.generate_chat(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content}
            ],
            model=request.model,
            format_json=False
        )
        reply_text = chat_resp.get("content", "").strip()
        model_used = chat_resp.get("model", "qwen3.5")
    except Exception as ex:
        logger.warning(f"Ollama chat no disponible ({ex}), aplicando respuesta fundamentada:")
        # Honestidad: avisar ANTES que cualquier contenido que la IA está caída.
        # Las respuestas de referencia de temas predefinidos se conservan, pero
        # etiquetadas explícitamente como tales (sin inferencia de IA).
        notice = (
            "⚠️ **La IA está temporalmente no disponible:** no se pudo conectar "
            "con el servidor Ollama local. Inténtalo de nuevo más tarde."
        )
        reference_label = "*Respuesta de referencia (sin inferencia de IA):*\n\n"
        q = request.message.lower()
        if "confidencialidad" in q or "lfppi" in q or "secreto" in q:
            reply_text = (
                notice + "\n\n" + reference_label +
                "**Cláusula de Confidencialidad y Secreto Industrial (LFPPI):**\n\n"
                "Conforme a los Artículos 82, 85 y 386 de la Ley Federal de Protección a la Propiedad Industrial:\n\n"
                "> *\"Las Partes se obligan a guardar estricta reserva y secreto industrial sobre toda la información técnica, comercial o financiera...\"*\n\n"
                "**Requisitos esenciales:**\n"
                "1. Especificar los medios físicos y digitales donde consta la información reservada.\n"
                "2. Señalar que se adoptaron las medidas de control y leyendas de confidencialidad necesarias.\n"
                "3. Vigencia recomendada: 5 años posteriores a la terminación del contrato."
            )
        elif "pagaré" in q or "lgtoc" in q or "título" in q:
            reply_text = (
                notice + "\n\n" + reference_label +
                "**Requisitos del Pagaré conforme a la Legislación Mexicana:**\n\n"
                "De acuerdo con el Artículo 170 de la Ley General de Títulos y Operaciones de Crédito (LGTOC), debe contener:\n\n"
                "1. La mención de ser pagaré, inserta en el texto del documento.\n"
                "2. La promesa incondicional de pagar una suma determinada de dinero.\n"
                "3. El nombre de la persona a quien ha de hacerse el pago.\n"
                "4. La época y el lugar del pago.\n"
                "5. La fecha y el lugar en que se subscriba el documento.\n"
                "6. La firma del suscriptor o de la persona que firme a su ruego o en su nombre."
            )
        elif "mercantil" in q or "plazo" in q or "demanda" in q or "contestación" in q:
            reply_text = (
                notice + "\n\n" + reference_label +
                "**Términos Procesales en Juicio Oral Mercantil (Código de Comercio):**\n\n"
                "Conforme al Artículo 1378 del Código de Comercio, el demandado cuenta con un término de **nueve días hábiles** siguientes a aquel en que surta efectos el emplazamiento para dar contestación a la demanda por escrito."
            )
        else:
            reply_text = (
                notice + "\n\n"
                "No puedo analizar tu consulta sin conexión al servidor Ollama local. "
                "Verifica que el servidor esté en línea y vuelve a intentarlo más tarde."
            )
        model_used = "no disponible (Ollama sin conexión)"

    elapsed = int((time.time() - start_time) * 1000)
    return AIChatMessageResponse(
        reply=reply_text,
        model=model_used,
        execution_time_ms=elapsed
    )


@router.get("/models", response_model=List[AIModelInfo], summary="Listar modelos locales instalados en Ollama")
async def list_ai_models(current_user: User = Depends(get_current_user)):
    """Consulta los modelos reales disponibles en la instancia local de Ollama (localhost:11434)."""
    raw_models = await ollama_client.list_models()
    models_info = []
    for m in raw_models:
        details = m.get("details", {})
        models_info.append(AIModelInfo(
            name=m["name"],
            size_bytes=m.get("size", 0),
            parameter_size=details.get("parameter_size"),
            quantization_level=details.get("quantization_level"),
            capabilities=m.get("capabilities", []),
            family=details.get("family")
        ))
    return models_info


async def _run_analysis_in_background(
    analysis_id: UUID,
    tenant_id: UUID,
    document_id: UUID,
    agent_type: str,
    model: Optional[str],
    user_prompt: Optional[str],
    user_id: Optional[UUID]
) -> None:
    """
    Ejecuta el análisis de IA fuera del ciclo de la petición HTTP.

    NOTA: corre dentro del proceso web de uvicorn; NO hay un servicio worker
    aparte en Railway. Si el servicio web se reinicia, un análisis en curso
    se pierde y se puede re-ejecutar desde el tablero. Usa una sesión de base
    de datos propia porque la de la petición ya se cerró cuando corre el trabajo.
    """
    db = SessionLocal()
    try:
        await AIOrchestrator.execute_analysis_job(
            db=db,
            analysis_id=analysis_id,
            tenant_id=tenant_id,
            document_id=document_id,
            agent_type=agent_type,
            model=model,
            user_prompt=user_prompt,
            user_id=user_id
        )
    except Exception:
        logger.exception(f"Error inesperado en el trabajo de análisis {analysis_id}")
    finally:
        db.close()


@router.post("/analyze/{document_id}", response_model=AIAnalysisResponse, status_code=202, summary="Ejecutar análisis de IA con agente especializado (en segundo plano)")
async def analyze_document(
    document_id: UUID,
    request: AIAnalysisRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Inicia un agente de IA (Clasificador, Extractor, Analista, Riesgos, Redactor, Verificador)
    utilizando Ollama local con aislamiento estricto y cero filtración externa.

    Responde de inmediato con 202 y el registro en estado "processing": en CPU
    la inferencia de Ollama tarda varios minutos y no cabe en una petición HTTP
    (el análisis síncrono se cortaba por timeout). El resultado se consulta en
    el historial del documento (GET /analyses/{document_id}) hasta que el
    registro pase a completado o a "failed".
    """
    if current_user.role == "SUPER_ADMIN":
        raise ForbiddenException("El administrador de plataforma no tiene acceso al análisis de documentos de despachos.")

    # Guarda: no aceptar un trabajo que fallará después si Ollama no tiene
    # ningún modelo disponible. Mejor un 503 claro ahora que un 202 que
    # termina en "failed" minutos después.
    available_models = await ollama_client.list_models()
    if not available_models:
        raise AppException(
            "Ollama no disponible: no hay modelos detectados. Revisa el túnel/servidor Ollama antes de intentar un análisis.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="OLLAMA_UNAVAILABLE",
        )

    analysis = AIOrchestrator.create_analysis_job(
        db=db,
        tenant_id=current_user.tenant_id,
        document_id=document_id,
        agent_type=request.agent_type,
        model=request.model,
        user_prompt=request.user_prompt,
        user_id=current_user.id
    )

    background_tasks.add_task(
        _run_analysis_in_background,
        analysis_id=analysis.id,
        tenant_id=current_user.tenant_id,
        document_id=document_id,
        agent_type=request.agent_type,
        model=request.model,
        user_prompt=request.user_prompt,
        user_id=current_user.id
    )

    return analysis


@router.get("/analyses/{document_id}", response_model=List[AIAnalysisResponse], summary="Historial de análisis de un documento")
def list_document_analyses(
    document_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Consulta todas las evaluaciones y dictámenes generados por los agentes de IA para este documento."""
    if current_user.role == "SUPER_ADMIN":
        raise ForbiddenException("Acceso restringido al plano de control.")

    return AIOrchestrator.list_analyses_for_document(
        db=db,
        tenant_id=current_user.tenant_id,
        document_id=document_id
    )


@router.get("/analyses/detail/{analysis_id}", response_model=AIAnalysisResponse, summary="Detalle de un análisis específico")
def get_analysis_detail(
    analysis_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Obtiene la salida estructurada completa, prompts y métricas de consumo de una corrida de IA."""
    if current_user.role == "SUPER_ADMIN":
        raise ForbiddenException("Acceso restringido al plano de control.")

    analysis = db.query(AIAnalysis).filter(
        AIAnalysis.id == analysis_id,
        AIAnalysis.tenant_id == current_user.tenant_id
    ).first()

    if not analysis:
        raise NotFoundException("Análisis no encontrado en este despacho")

    return analysis

from typing import Dict, Any, Optional, List, Tuple
from uuid import UUID
from sqlalchemy.orm import Session
from app.core.logging import logger
from app.core.errors import NotFoundException, ValidationException
from app.models.document import Document
from app.models.ai import AIAnalysis, AIAgentType
from app.models.audit_log import AuditLog
from app.services.ai.agents.classifier_agent import DocumentClassifierAgent
from app.services.ai.agents.extractor_agent import InformationExtractorAgent
from app.services.ai.agents.clause_analyst_agent import ClauseAnalystAgent
from app.services.ai.agents.risk_detector_agent import RiskDetectorAgent
from app.services.ai.agents.researcher_agent import LegalResearcherAgent
from app.services.ai.agents.drafter_agent import LegalDraftingAgent
from app.services.ai.agents.verifier_agent import ResultVerifierAgent

AGENTS_MAP = {
    AIAgentType.CLASSIFIER: DocumentClassifierAgent,
    AIAgentType.EXTRACTOR: InformationExtractorAgent,
    AIAgentType.CLAUSE_ANALYST: ClauseAnalystAgent,
    AIAgentType.RISK_DETECTOR: RiskDetectorAgent,
    AIAgentType.RESEARCHER: LegalResearcherAgent,
    AIAgentType.DRAFTER: LegalDraftingAgent,
    AIAgentType.VERIFIER: ResultVerifierAgent,
}

# Estado guardado en `structured_output` (y en `input_params.job_status`)
# mientras el análisis corre en segundo plano. El modelo AIAnalysis no tiene
# columna de estado, así que el estado vive dentro del JSON y no requiere
# migración de base de datos.
ANALYSIS_STATUS_PROCESSING = "processing"
ANALYSIS_STATUS_FAILED = "failed"


class AIOrchestrator:
    @staticmethod
    def _validate_document_and_text(
        db: Session,
        tenant_id: UUID,
        document_id: UUID
    ) -> Tuple[Document, str]:
        """Valida que el documento pertenezca al despacho y tenga texto extraído."""
        doc = db.query(Document).filter(
            Document.id == document_id,
            Document.tenant_id == tenant_id
        ).first()

        if not doc:
            raise NotFoundException("Documento no encontrado o no pertenece a este despacho")

        text_content = doc.metadata_record.raw_text if doc.metadata_record else None
        if not text_content or len(text_content.strip()) < 10:
            raise ValidationException("El documento no contiene texto extraído suficiente para análisis.")

        return doc, text_content

    @staticmethod
    def _validate_agent_type(agent_type: str) -> None:
        if agent_type != AIAgentType.FULL_SUITE and agent_type not in AGENTS_MAP:
            raise ValidationException(f"Tipo de agente no reconocido: '{agent_type}'. Agentes disponibles: {list(AGENTS_MAP.keys())}")

    @staticmethod
    async def _execute_single_agent(
        agent_type: str,
        text_content: str,
        model: Optional[str] = None,
        user_prompt: Optional[str] = None
    ) -> Dict[str, Any]:
        """Ejecuta un agente individual y devuelve los campos a persistir."""
        agent_cls = AGENTS_MAP[agent_type]
        logger.info(f"Invocando agente {agent_type} con modelo {model or 'óptimo'}")

        agent_result = await agent_cls.run(
            document_text=text_content,
            user_prompt=user_prompt,
            model=model
        )

        return {
            "model_used": agent_result["model_used"],
            "prompt_template": agent_result["prompt_template"],
            "input_params": {"model": model, "user_prompt": user_prompt},
            "structured_output": agent_result["structured_output"],
            "raw_response": str(agent_result.get("structured_output")),
            "tokens_prompt": agent_result["tokens_prompt"],
            "tokens_completion": agent_result["tokens_completion"],
            "latency_ms": agent_result["latency_ms"],
        }

    @staticmethod
    async def _execute_full_suite(
        text_content: str,
        model: Optional[str] = None,
        document_id: Optional[UUID] = None
    ) -> Dict[str, Any]:
        """Ejecuta la corrida coordinada Clasificador + Riesgos + Verificador."""
        logger.info(f"Ejecutando FULL_SUITE para doc {document_id}")

        # 1. Clasificación
        cls_res = await DocumentClassifierAgent.run(document_text=text_content, model=model)
        # 2. Detección de Riesgos
        risk_res = await RiskDetectorAgent.run(document_text=text_content, model=model)
        # 3. Verificación y Auditoría Epistémica
        ver_res = await ResultVerifierAgent.run(document_text=text_content, model=model)

        total_tokens_prompt = cls_res["tokens_prompt"] + risk_res["tokens_prompt"] + ver_res["tokens_prompt"]
        total_tokens_completion = cls_res["tokens_completion"] + risk_res["tokens_completion"] + ver_res["tokens_completion"]
        total_latency_ms = cls_res["latency_ms"] + risk_res["latency_ms"] + ver_res["latency_ms"]

        combined_output = {
            "classification": cls_res["structured_output"],
            "risk_analysis": risk_res["structured_output"],
            "verification": ver_res["structured_output"],
            "epistemic_summary": ver_res["structured_output"].get("epistemic_breakdown", {})
        }

        return {
            "model_used": cls_res["model_used"],
            "prompt_template": "Coordinación Full Suite (Clasificador + Riesgos + Verificador)",
            "input_params": {"pipeline": "FULL_SUITE", "model": model},
            "structured_output": combined_output,
            "raw_response": "Full suite execution completed",
            "tokens_prompt": total_tokens_prompt,
            "tokens_completion": total_tokens_completion,
            "latency_ms": total_latency_ms,
        }

    @staticmethod
    async def _execute_pipeline(
        agent_type: str,
        text_content: str,
        model: Optional[str] = None,
        user_prompt: Optional[str] = None,
        document_id: Optional[UUID] = None
    ) -> Dict[str, Any]:
        """Ejecuta el agente (o la suite completa) y devuelve los campos a persistir."""
        if agent_type == AIAgentType.FULL_SUITE:
            return await AIOrchestrator._execute_full_suite(
                text_content=text_content,
                model=model,
                document_id=document_id
            )
        return await AIOrchestrator._execute_single_agent(
            agent_type=agent_type,
            text_content=text_content,
            model=model,
            user_prompt=user_prompt
        )

    @staticmethod
    async def analyze_document(
        db: Session,
        tenant_id: UUID,
        document_id: UUID,
        agent_type: str = AIAgentType.CLASSIFIER,
        model: Optional[str] = None,
        user_prompt: Optional[str] = None,
        user_id: Optional[UUID] = None
    ) -> AIAnalysis:
        """Ejecuta un agente de IA específico sobre un documento y persiste el análisis (síncrono).

        Se mantiene por compatibilidad. El endpoint HTTP usa el flujo en segundo
        plano (create_analysis_job + execute_analysis_job).
        """
        _, text_content = AIOrchestrator._validate_document_and_text(db, tenant_id, document_id)
        AIOrchestrator._validate_agent_type(agent_type)

        result = await AIOrchestrator._execute_pipeline(
            agent_type=agent_type,
            text_content=text_content,
            model=model,
            user_prompt=user_prompt,
            document_id=document_id
        )

        # Persistir registro de análisis inmutable
        analysis = AIAnalysis(
            tenant_id=tenant_id,
            document_id=document_id,
            created_by_id=user_id,
            agent_type=agent_type,
            **result
        )
        db.add(analysis)

        # Registrar en Auditoría (la suite completa no generaba registro de auditoría)
        if agent_type != AIAgentType.FULL_SUITE:
            audit = AuditLog(
                tenant_id=tenant_id,
                user_id=user_id,
                action="AI_DOCUMENT_ANALYSIS",
                resource_type="DOCUMENT",
                resource_id=str(document_id),
                details={
                    "agent_type": agent_type,
                    "model": result["model_used"],
                    "latency_ms": result["latency_ms"]
                }
            )
            db.add(audit)
        db.commit()
        db.refresh(analysis)

        return analysis

    @staticmethod
    def create_analysis_job(
        db: Session,
        tenant_id: UUID,
        document_id: UUID,
        agent_type: str = AIAgentType.CLASSIFIER,
        model: Optional[str] = None,
        user_prompt: Optional[str] = None,
        user_id: Optional[UUID] = None
    ) -> AIAnalysis:
        """Valida y crea el registro del análisis en estado 'processing'.

        Es síncrono y rápido (solo validación + inserción), por lo que el
        endpoint HTTP puede responder 202 de inmediato y el trabajo pesado
        corre después en segundo plano.
        """
        AIOrchestrator._validate_document_and_text(db, tenant_id, document_id)
        AIOrchestrator._validate_agent_type(agent_type)

        analysis = AIAnalysis(
            tenant_id=tenant_id,
            document_id=document_id,
            created_by_id=user_id,
            agent_type=agent_type,
            model_used=model or "pending",
            prompt_template="Análisis en curso (segundo plano)",
            input_params={"model": model, "user_prompt": user_prompt, "job_status": ANALYSIS_STATUS_PROCESSING},
            structured_output={"status": ANALYSIS_STATUS_PROCESSING},
            raw_response=None,
            tokens_prompt=0,
            tokens_completion=0,
            latency_ms=0
        )
        db.add(analysis)
        db.commit()
        db.refresh(analysis)

        return analysis

    @staticmethod
    async def execute_analysis_job(
        db: Session,
        analysis_id: UUID,
        tenant_id: UUID,
        document_id: UUID,
        agent_type: str = AIAgentType.CLASSIFIER,
        model: Optional[str] = None,
        user_prompt: Optional[str] = None,
        user_id: Optional[UUID] = None
    ) -> Optional[AIAnalysis]:
        """Ejecuta el trabajo en segundo plano y actualiza el registro creado.

        Debe llamarse con una sesión propia (no la de la petición HTTP, que ya
        se cerró cuando corre el trabajo). Si la inferencia falla, el registro
        queda en estado 'failed' con el error, para que el tablero lo muestre
        sin esperar al límite del sondeo. Nunca lanza excepciones.
        """
        analysis = db.query(AIAnalysis).filter(
            AIAnalysis.id == analysis_id,
            AIAnalysis.tenant_id == tenant_id
        ).first()

        if not analysis:
            logger.error(f"Trabajo de análisis {analysis_id} no encontrado; no se puede ejecutar.")
            return None

        try:
            _, text_content = AIOrchestrator._validate_document_and_text(db, tenant_id, document_id)

            result = await AIOrchestrator._execute_pipeline(
                agent_type=agent_type,
                text_content=text_content,
                model=model,
                user_prompt=user_prompt,
                document_id=document_id
            )

            analysis.model_used = result["model_used"]
            analysis.prompt_template = result["prompt_template"]
            analysis.input_params = result["input_params"]
            analysis.structured_output = result["structured_output"]
            analysis.raw_response = result["raw_response"]
            analysis.tokens_prompt = result["tokens_prompt"]
            analysis.tokens_completion = result["tokens_completion"]
            analysis.latency_ms = result["latency_ms"]

            # Registrar en Auditoría (la suite completa no generaba registro de auditoría)
            if agent_type != AIAgentType.FULL_SUITE:
                audit = AuditLog(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    action="AI_DOCUMENT_ANALYSIS",
                    resource_type="DOCUMENT",
                    resource_id=str(document_id),
                    details={
                        "agent_type": agent_type,
                        "model": result["model_used"],
                        "latency_ms": result["latency_ms"]
                    }
                )
                db.add(audit)

            db.commit()
            db.refresh(analysis)
            logger.info(f"Análisis en segundo plano {analysis_id} completado para documento {document_id}")
            return analysis
        except Exception as ex:
            logger.exception(f"Fallo el análisis en segundo plano {analysis_id}: {ex}")
            try:
                analysis.structured_output = {"status": ANALYSIS_STATUS_FAILED, "error": str(ex)[:500]}
                analysis.input_params = {**(analysis.input_params or {}), "job_status": ANALYSIS_STATUS_FAILED}
                db.commit()
            except Exception:
                logger.exception(f"No se pudo registrar el fallo del análisis {analysis_id}")
                db.rollback()
            return analysis

    @staticmethod
    def list_analyses_for_document(
        db: Session,
        tenant_id: UUID,
        document_id: UUID
    ) -> List[AIAnalysis]:
        """Consulta el historial de análisis de IA de un documento."""
        return db.query(AIAnalysis).filter(
            AIAnalysis.document_id == document_id,
            AIAnalysis.tenant_id == tenant_id
        ).order_by(AIAnalysis.created_at.desc()).all()

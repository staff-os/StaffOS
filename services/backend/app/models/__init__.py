"""Import all models so SQLAlchemy can detect them."""

from app.models.agent_capability_profile import AgentCapabilityProfile  # noqa: F401
from app.models.agent_config_version import AgentConfigVersion  # noqa: F401
from app.models.agent_run import AgentRun  # noqa: E402,F401
from app.models.agent_run_event import AgentRunEvent  # noqa: E402,F401
from app.models.backup import InstanceBackup  # noqa: F401
from app.models.base import Base, BaseModel  # noqa: F401
from app.models.blackboard import Blackboard  # noqa: F401
from app.models.blackboard_file import BlackboardFile  # noqa: F401
from app.models.blackboard_post import BlackboardPost  # noqa: F401
from app.models.blackboard_reply import BlackboardReply  # noqa: F401
from app.models.cluster import Cluster  # noqa: F401
from app.models.conversation import Conversation  # noqa: F401
from app.models.dead_letter import DeadLetter  # noqa: F401
from app.models.decision_record import DecisionRecord  # noqa: F401
from app.models.delivery_log import DeliveryLog  # noqa: F401
from app.models.deploy_record import DeployRecord  # noqa: F401
from app.models.dispatch_run import DispatchRun  # noqa: F401
from app.models.engine_version import EngineVersion  # noqa: F401
from app.models.environment import Environment  # noqa: F401
from app.models.event_log import EventLog  # noqa: F401
from app.models.external_idempotency_key import (  # noqa: E402,F401
    ExternalIdempotencyKey,
)
from app.models.idempotency_cache import IdempotencyCache  # noqa: F401
from app.models.instance import Instance  # noqa: F401
from app.models.instance_api_key import InstanceApiKey  # noqa: F401
from app.models.instance_llm_override import InstanceLlmOverride  # noqa: F401
from app.models.instance_mcp_server import InstanceMcpServer  # noqa: F401
from app.models.instance_member import InstanceMember  # noqa: F401
from app.models.instance_provider_config import InstanceProviderConfig  # noqa: F401
from app.models.instance_schedule import InstanceSchedule  # noqa: F401
from app.models.instance_schedule_run import InstanceScheduleRun  # noqa: F401
from app.models.instance_template import InstanceTemplate, TemplateItem  # noqa: F401
from app.models.knowledge import (  # noqa: F401
    ExternalKnowledgeApi,
    KnowledgeBase,
    KnowledgeBaseAgent,
    KnowledgeBaseWorkspace,
    KnowledgeChunk,
    KnowledgeDocument,
)
from app.models.llm_usage_log import LlmUsageLog  # noqa: F401
from app.models.memory_consolidation import MemoryConsolidation  # noqa: F401
from app.models.memory_write_record import MemoryWriteRecord  # noqa: F401
from app.models.message_queue import MessageQueueItem  # noqa: F401
from app.models.message_schema import MessageSchema  # noqa: F401
from app.models.oauth_connection import UserOAuthConnection  # noqa: F401
from app.models.operation_audit_log import OperationAuditLog  # noqa: F401
from app.models.org_embedding_model import (  # noqa: F401
    OrgEmbeddingModel,
    SystemEmbeddingModel,
)
from app.models.org_llm_key import (  # noqa: F401
    OrgLlmKey,
    OrgModelProvider,
    SystemLlmKey,
)
from app.models.org_required_skill import (  # noqa: F401
    OrgRequiredSkill,
    SystemRequiredSkill,
)
from app.models.org_rerank_model import (  # noqa: F401
    OrgRerankModel,
    SystemRerankModel,
)
from app.models.org_smtp_config import (  # noqa: F401
    OrgSmtpConfig,
    SystemSmtpConfig,
)
from app.models.organization import Organization  # noqa: F401
from app.models.post_read import PostRead  # noqa: F401
from app.models.project import Project  # noqa: F401
from app.models.project_decision import ProjectDecision  # noqa: F401
from app.models.project_deliverable import ProjectDeliverable  # noqa: F401
from app.models.project_member import ProjectMember  # noqa: F401
from app.models.skill import (  # noqa: F401
    InstanceSkill,
    Skill,
)
from app.models.sop import Sop, SopEdge, SopNode  # noqa: F401
from app.models.sse_connection import SSEConnection  # noqa: F401
from app.models.system_config import SystemConfig  # noqa: F401
from app.models.task_case import TaskCase  # noqa: F401
from app.models.triage_decision import TriageDecision  # noqa: F401
from app.models.trust_policy import TrustPolicy  # noqa: F401
from app.models.user import User  # noqa: F401
from app.models.user_llm_config import UserLlmConfig  # noqa: F401
from app.models.user_llm_key import UserLlmKey  # noqa: F401
from app.models.user_organization import UserOrganization  # noqa: F401
from app.models.webhook_endpoint import WebhookEndpoint  # noqa: F401
from app.models.workbench_session import SessionKind, WorkbenchSession  # noqa: F401
from app.models.workspace import Workspace  # noqa: F401
from app.models.workspace_agent import WorkspaceAgent  # noqa: F401
from app.models.workspace_deploy import WorkspaceDeploy  # noqa: F401
from app.models.workspace_file import WorkspaceFile  # noqa: F401
from app.models.workspace_member import WorkspaceMember  # noqa: F401
from app.models.workspace_message import WorkspaceMessage  # noqa: F401
from app.models.workspace_objective import WorkspaceObjective  # noqa: F401
from app.models.workspace_schedule import WorkspaceSchedule  # noqa: F401
from app.models.workspace_task import WorkspaceTask  # noqa: F401
from app.models.workspace_template import WorkspaceTemplate  # noqa: F401

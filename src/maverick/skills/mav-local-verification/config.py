from maverick.models import SkillConfig
from maverick.names import MAV_LOCAL_VERIFICATION

CONFIG = SkillConfig(
    name=MAV_LOCAL_VERIFICATION,
    description=(
        "Use before any git push, including a plain \"commit and push\" request. Run lint, typecheck and tests locally, each as its own command with its exit status read (never piped into tail/head), then push in a separate command only after they pass. Covers discovering project verification commands, run order, scope-appropriate checks, and fixing failures."
    ),
    user_invocable=False,
    disable_model_invocation=False,
    depends_on=[],
)

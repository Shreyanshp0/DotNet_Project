"""Structured execution planner using only discovered ASP.NET capabilities."""

from apps.agent.worker.schemas import (
    CapabilitySpec,
    ExecutionPlan,
    IntentResult,
    IntentType,
    PlanStep,
)

# Maps (intent_type, operation) to candidate capability IDs (must exist in discovered_capabilities).
_INTENT_TO_CAPABILITIES: dict[tuple[IntentType, str], list[str]] = {
    (IntentType.NAVIGATION, "open_page"): ["navigation.open_page"],
    (IntentType.NAVIGATION, "open_journal"): ["navigation.open_journal"],
    (IntentType.NAVIGATION, "open_mood"): ["navigation.open_mood"],
    (IntentType.NAVIGATION, "open_insights"): ["navigation.open_insights"],
    (IntentType.NAVIGATION, "open_parent_dashboard"): ["navigation.open_parent_dashboard"],
    (IntentType.JOURNAL, "create_draft"): ["navigation.open_page", "journal.draft"],
    (IntentType.JOURNAL, "create_entry"): ["journal.draft"],
    (IntentType.JOURNAL, "save_entry"): ["journal.submit"],
    (IntentType.JOURNAL, "get_history"): ["journal.get_entries"],
    (IntentType.MOOD, "record"): ["mood.record"],
    (IntentType.MOOD, "get_history"): ["mood.get_today"],
    (IntentType.MOOD, "get_trends"): ["mood.get_trends"],
    (IntentType.ASSESSMENT, "start"): ["assessment.start"],
    (IntentType.ASSESSMENT, "get_history"): ["assessment.get_history"],
    (IntentType.ASSESSMENT, "submit"): ["assessment.submit"],
    (IntentType.INSIGHTS, "get_weekly"): ["insights.get_weekly"],
    (IntentType.INSIGHTS, "compare_weekly"): ["insights.get_weekly"],
    (IntentType.INSIGHTS, "get_daily"): ["insights.get_daily_summary"],
    (IntentType.INSIGHTS, "get_latest_report"): ["reports.get_latest"],
    (IntentType.INSIGHTS, "get_child"): ["insights.get_child_summary"],
    (IntentType.ACTIVITIES, "start_breathing"): ["breathing.start"],
    (IntentType.ACTIVITIES, "start_game"): ["game.start"],
    (IntentType.PARENT_DASHBOARD, "list_children"): ["parent.get_linked_children"],
    (IntentType.PARENT_DASHBOARD, "get_child_summary"): ["parent.get_child_summary"],
    (IntentType.PARENT_DASHBOARD, "get_weekly"): ["insights.get_weekly"],
    (IntentType.PARENT_DASHBOARD, "compare_weekly"): ["insights.get_weekly"],
    (IntentType.PARENT_DASHBOARD, "get_daily"): ["insights.get_daily_summary"],
    (IntentType.PARENT_DASHBOARD, "get_latest_report"): ["reports.get_latest"],
    (IntentType.PARENT_DASHBOARD, "get_mood_trends"): ["mood.get_trends"],
    (IntentType.PARENT_DASHBOARD, "get_assessment_history"): ["assessment.get_history"],
    (IntentType.PARENT_DASHBOARD, "create_action_plan"): ["action_plan.create"],
    (IntentType.PROFILE, "get_summary"): ["profile.get_current"],
    (IntentType.PROFILE, "list_memories"): ["memory.list"],
    (IntentType.PROFILE, "delete_memory"): ["memory.delete"],
}


def build_execution_plan(
    intent: IntentResult,
    discovered: list[CapabilitySpec],
    input_text: str,
) -> tuple[ExecutionPlan | None, list[str]]:
    """Build a validated ExecutionPlan using only discovered capabilities."""
    if not intent.is_action_oriented or intent.intent_type in (IntentType.CONVERSATION, IntentType.UNKNOWN):
        return None, list(intent.missing_information)

    cap_map = {c.capability_id: c for c in discovered if c.is_enabled}
    operation = intent.operation

    # Enforce draft vs explicit save distinction for journal entries
    if intent.intent_type == IntentType.JOURNAL and operation in ("create_entry", "write"):
        lower = (input_text or "").lower()
        operation = "save_entry" if "save" in lower or "submit" in lower else "create_draft"

    candidate_ids = _INTENT_TO_CAPABILITIES.get((intent.intent_type, operation), [])
    selected_specs = [cap_map[cid] for cid in candidate_ids if cid in cap_map]

    # Fallback: if navigation wasn't registered, keep only the primary action capability
    if not selected_specs:
        return None, list(intent.missing_information)

    missing = list(intent.missing_information)
    for spec in selected_specs:
        for req in spec.required_parameters:
            if req not in intent.parameters and req not in missing:
                missing.append(req)

    steps: list[PlanStep] = []
    for idx, spec in enumerate(selected_specs, start=1):
        raw_params = dict(intent.parameters)
        if spec.allowed_parameters:
            allowed_set = set(spec.allowed_parameters)
            step_params = {k: v for k, v in raw_params.items() if k in allowed_set}
        else:
            step_params = raw_params
        steps.append(
            PlanStep(
                step=idx,
                action=spec.capability_id,
                description=spec.description or spec.name,
                parameters=step_params,
                depends_on=[idx - 1] if idx > 1 else [],
            )
        )

    primary_action = steps[-1].action
    plan = ExecutionPlan(
        task_type=primary_action,
        steps=steps,
        requires_approval=any(s.requires_confirmation for s in selected_specs),
        execution_status="planned",
    )
    return plan, missing

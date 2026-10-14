"""
LangGraph state definition for the iterative diagnostic investigation workflow.

This module defines the typed state that flows through the investigation StateGraph,
carrying all context needed between nodes: incident data, turn tracking,
accumulated evidence, investigation trace, hypotheses, model decisions, and final results.
"""

from typing import Any, Dict, List, Optional
from typing_extensions import TypedDict

from app.investigation.models import (
    DiagnosticTurnDecision,
    InvestigationStep,
    StructuredInvestigationOutput,
    SupportingEvidenceItem,
    DiagnosticObservation,
)


class InvestigationGraphState(TypedDict, total=False):
    """
    Typed state dictionary for the LangGraph investigation StateGraph.

    All graph nodes read and write to this shared state.
    Fields use total=False so nodes can incrementally populate them.
    """

    # --- Incident context (set once at graph entry) ---
    incident_id: str
    context: Dict[str, Any]
    strict: bool

    # --- Turn tracking ---
    current_turn: int
    max_turns: int

    # --- Accumulated investigation data ---
    accumulated_evidence: List[Dict[str, Any]]
    trace: List[InvestigationStep]
    diagnostic_checks_performed: List[str]
    newly_gathered_evidence: List[SupportingEvidenceItem]
    current_revised_hypotheses: List[str]

    # --- Available tools spec (computed once) ---
    available_tools_spec: List[Dict[str, Any]]

    # --- Current turn decision (set by investigate node, consumed by routing/execute) ---
    current_decision: Optional[DiagnosticTurnDecision]
    current_observation: Optional[DiagnosticObservation]

    # --- Final output ---
    final_output: Optional[StructuredInvestigationOutput]

    # --- Error / termination ---
    error: Optional[str]
    terminated: bool

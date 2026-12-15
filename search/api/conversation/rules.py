"""Rule IDs used by the conversation planning inventory."""

from ..shared.stages import PlanningStage

READ: PlanningStage = "Read"
PROPOSE: PlanningStage = "Propose"
CHECK: PlanningStage = "Check"
COMMIT: PlanningStage = "Commit"

RULES_BY_CONDITION: dict[
    str, dict[tuple[PlanningStage, ...], dict[str, str]]
] = {
    "action": {
        (READ, CHECK): {
            "A01": (
                "Frame scope from the full turn and eligible pending replies."
            ),
            "A04": "Bound file format scanning for current and pending text.",
            "A05": (
                "Clarify unresolved references or reuse an existing search."
            ),
            "A06": (
                "Resolve a shown choice and verify its committed conditions."
            ),
            "A07": "Drop obsolete pending text when a turn changes subjects.",
            "A08": "Keep the subject on condition-only switches.",
            "A16": "Recover missing research subjects from stated terms.",
            "A19": ("Recover scope-approved searches from planner rejection."),
            "A23": (
                "Recover a search from sufficient clues or an exact option."
            ),
            "A24": ("Search when an optional filter is unresolved."),
            "A26": "Keep original quotations distinct from planner context.",
        },
        (CHECK,): {
            "A02": (
                "Apply scope overrides only to eligible out-of-scope turns."
            ),
            "A03": (
                "Carry exact scope hits only for the original literal query."
            ),
            "A18": (
                "Ground subject keep or set before choosing the search action."
            ),
            "A20": (
                "Match clarification detail and reason to the checked action."
            ),
            "A21": "Recover explicit retained time across a new subject.",
            "A22": "Apply the usable parts of a compound condition edit.",
            "A25": "Refine an existing browse when a topic is supplied.",
        },
        (READ, CHECK, COMMIT): {
            "A09": "Scope clear-all text and describe the cleared conditions.",
        },
        (READ, PROPOSE): {
            "A10": "Choose planner context from the current shown records.",
        },
        (PROPOSE,): {
            "A11": "Build the bounded and normalized planner payload.",
            "A12": ("Prompt for actions and grounded conditions."),
        },
        (PROPOSE, CHECK): {
            "A13": (
                "Constrain action, reason, condition shape, and output size."
            ),
            "A14": (
                "Classify malformed proposals and recover eligible conditions."
            ),
            "A15": "Bound and prioritize the single proposal retry.",
            "A17": "Ground each field and retry missing decision evidence.",
        },
    },
    "time": {
        (READ, CHECK): {
            "T01": (
                "Distinguish dates from quantity, title, and update wording."
            ),
            "T02": ("Normalize calendars while preserving date precision."),
            "T03": "Resolve abbreviated years only with unique era evidence.",
            "T04": (
                "Confirm reversed bounds and report only applied assumptions."
            ),
            "T05": "Merge touching periods and clarify disjoint additions.",
            "T06": "Use a bare date reply only for a single pending date.",
            "T07": "Apply independently grounded civil date refinements.",
            "T08": "Browse with a single usable standalone period.",
            "T09": "Omit vague recency when no supported interval applies.",
            "T12": (
                "Recognize time waivers, ordering requests, and cancellations."
            ),
            "T14": "Retain grounded lunar wording for keyword recall.",
            "T15": "Intersect a time exclusion with the existing bounds.",
            "T19": (
                "Offer grounded alternatives for combined periods and formats."
            ),
            "T21": "Treat historical eras as subject words where appropriate.",
        },
        (READ, PROPOSE, CHECK): {
            "T10": "Enumerate and constrain exact relative date phrases.",
            "T23": "Distinguish coverage from publication and update dates.",
        },
        (CHECK,): {
            "T11": (
                "Resolve grounded relative dates against the trusted clock."
            ),
            "T13": "Keep prior time only where the edit allows it.",
            "T16": (
                "Match proposed civil bounds to stated or confirmed bounds."
            ),
            "T17": "Use an explicit coverage year over incidental quantities.",
            "T18": "Check selected periods and time keep or clear decisions.",
            "T22": "Require a relaxed period to contain both prior bounds.",
            "T24": "Recover usable conditions when time checking fails.",
        },
        (CHECK, COMMIT): {
            "T20": "Verify actual committed coverage against literal dates.",
        },
    },
    "files": {
        (READ, CHECK): {
            "F01": (
                "Recognize named formats, aliases, and unsupported formats."
            ),
            "F02": (
                "Recover the subject left after removing file request wording."
            ),
            "F04": "Use eligible pending formats after a date confirmation.",
            "F05": "Check file-group commands, modes, and edit limits.",
            "F06": "Require a full extension operand with literal evidence.",
            "F07": (
                "Apply separately stated coverage and file extension edits."
            ),
            "F09": "Build a browse plan from a complete filter-only request.",
        },
        (CHECK,): {
            "F03": (
                "Ground file include and exclude edits in evidence and state."
            ),
            "F08": "Check file-group keep, clear, and relaxation decisions.",
            "F10": ("Check whether a topicless file request can browse."),
            "F11": "Use both an exact date and a supported file format.",
            "F12": (
                "Require a verified catalog miss before switching to browse."
            ),
        },
    },
    "place": {
        (READ, CHECK): {
            "P01": (
                "Read distance wording and check usable location refinements."
            ),
            "P02": "Validate a located coordinate and the requested radius.",
            "P03": (
                "Resolve named areas, adjacency, and geographic preferences."
            ),
            "P04": "Require a supported union before filtering named areas.",
            "P05": (
                "Resolve relative places from names or verified prior anchors."
            ),
            "P10": "Separate place exclusions from other excluded words.",
            "P12": "Frame value and comparison questions as dataset searches.",
            "P13": "Report omitted preferences and rank explicit recency.",
        },
        (READ, PROPOSE, CHECK): {
            "P06": "Ground a shown-record place anchor against the catalog.",
        },
        (CHECK,): {
            "P07": "Apply the checked area, anchor, or ranking preference.",
            "P08": "Preserve or replace the subject during an area edit.",
            "P16": "Keep the area when the proposed edit does not widen it.",
        },
        (CHECK, COMMIT): {
            "P09": "Apply checked area choices and the explicit map priority.",
        },
    },
    "language": {
        (READ, CHECK, COMMIT): {
            "P11": (
                "Apply an explicit language prefix to the catalog language."
            ),
        },
        (PROPOSE, CHECK): {
            "P14": (
                "Supply bounded translations for bilingual recall and ranking."
            ),
        },
        (READ, CHECK): {
            "P15": "Omit unsupported language cues and suppress translation.",
            "P17": (
                "Share language cues across search and planner file browse."
            ),
        },
    },
    "catalog_and_state": {
        (PROPOSE, CHECK): {
            "C01": "Ground a question about an already shown dataset.",
            "C02": "Ground resource answers in eligible cited resources.",
            "C05": "Verify period-side choices against the shown positions.",
        },
        (READ, CHECK): {
            "C03": "Resolve an adjacent period request to a shown record.",
            "C07": (
                "Scope file-row and shown-content replies before responding."
            ),
        },
        (CHECK,): {
            "C04": (
                "Use catalog periods or version labels to find adjacent data."
            ),
            "C16": "Resolve and verify resource links for returned datasets.",
            "C17": (
                "Browse eligible catalog records in stable newest-first order."
            ),
        },
        (CHECK, COMMIT): {
            "C06": "Resolve and commit the selected catalog periods.",
            "C08": "Validate and apply typed condition-row edits.",
            "C10": "Drop conflicting file edits and retain other changes.",
            "C11": (
                "Sync the checked area-related topic to the committed plan."
            ),
            "C12": "Render omitted-condition notices from committed outcomes.",
            "C13": (
                "Commit literal fallback search after a missing model plan."
            ),
            "C15": (
                "Verify below-threshold file browse before switching results."
            ),
        },
        (COMMIT,): {
            "C09": "Apply the checked search to a fresh or copied state.",
            "C14": (
                "Hand off committed conditions and query forms to retrieval."
            ),
        },
    },
}

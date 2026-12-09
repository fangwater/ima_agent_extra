"""Version markers shared by extraction, replay and the versioned job queue."""

QUARTERLY_COMPARISON = "quarterly-fact-comparison-v1"
PAGE_TEXT_EVIDENCE = "fresh-page-text-evidence-v1"
ISSUE_DATE_FACTS = "historical-issue-date-facts-v1"
TWO_FACT_GUARD_SUFFIX = f"+{QUARTERLY_COMPARISON}+{PAGE_TEXT_EVIDENCE}"
FACT_VERSION_SUFFIX = f"{TWO_FACT_GUARD_SUFFIX}+{ISSUE_DATE_FACTS}"

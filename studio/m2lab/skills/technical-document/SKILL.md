---
name: technical-document
description: Playbook for specifications, datasheets, test and inspection reports, procedures, certificates and standards excerpts - extract requirements and key facts with citations, check consistency.
---
# Technical document

## Extract
- What the document is (spec, datasheet, test report, procedure, certificate, calculation), its ID, revision, date, owner.
- **Requirements**: every "shall"/"must" statement, with its value and unit. Use `add_items(section="key_facts")`,
  one row per requirement: {"text", "value", "unit", "type": "requirement"}.
- **Key figures**: ratings, limits, test results (measured vs. required, pass/fail).
- Referenced standards, materials, part and drawing numbers.

## Review checklist
- Requirements that contradict each other or other files in the drop (e.g. spec says 42CrMo4, drawing says C45).
- Test results outside the stated limits; missing acceptance criteria; missing units.
- Referenced documents or standards that are not identified precisely (no number or year).
- Personal data: placeholders like [REDACTED-EMAIL] mean the privacy gateway removed it. Do not mention the values.

## Graph links
document → references_standard, mentions (part / drawing), specifies (material), requires (concept).

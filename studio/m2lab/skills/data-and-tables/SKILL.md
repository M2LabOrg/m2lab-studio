---
name: data-and-tables
description: Playbook for spreadsheets, CSV, JSON, XML, YAML and log files - understand what the data describes, profile it, find quality issues and key facts.
---
# Data and tables

## Understand
- What does each table or record describe (orders, measurements, inventory, sensor data, configuration, logs)?
- Read the column profiles in `read_section(file_id, "tables")`: inferred types, fill ratio, min/max, distinct counts.
- Identify keys (IDs, part numbers, dates) and units.

## Extract
- Record 3 to 8 **key facts** with `add_items(section="key_facts")`: totals, ranges, outliers, time span, counts by category.
  Cite the table evidence ID (F#:X#) or text chunk.
- If it is really a BOM, classify it as `bill_of_materials` and follow that playbook instead.

## Review checklist
- Empty or mostly empty columns, mixed types in numeric columns, duplicate rows (rule checks already flag these: add context).
- Values outside plausible ranges (negative quantities, dates in the future, impossible measurements).
- Inconsistent units or formats within a column (mm vs m, 2026-01-02 vs 02/01/2026).
- Identifiers that also appear in other files of the drop or in the graph (`cross-checker`).

## Graph links
document → mentions (part / concept / project), lists_part when parts are listed.

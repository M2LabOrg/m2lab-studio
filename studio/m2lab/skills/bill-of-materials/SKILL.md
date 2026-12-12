---
name: bill-of-materials
description: Playbook for bills of materials and parts lists (Excel, CSV, tables in documents) - normalise rows, check quantities and part numbers, compare with drawings.
---
# Bill of materials

## Extract
- Map the columns: item, part number, description, material, quantity, unit, supplier, drawing reference.
- Use `read_section(file_id, "tables")` and `read_section(file_id, "bom")`. Add rows the parser missed with
  `add_items(section="bom")`, citing the table evidence.

## Review checklist
- Duplicate item numbers or part numbers (should lines be merged?).
- Missing or zero quantities; units missing where quantities are not pieces (m, kg, l).
- Part numbers that do not follow the pattern used by the rest of the list.
- Missing supplier or material for purchased / raw-material lines.
- **If a drawing is in the same drop**: every drawing BOM line is here with the same quantity, and vice versa.
  Ask the `cross-checker` to compare and to search the graph for where each part is used.

## Graph links
document → lists_part (qty); part → supplied_by (supplier); part → made_of (material).

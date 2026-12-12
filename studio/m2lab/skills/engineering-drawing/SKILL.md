---
name: engineering-drawing
description: Playbook for engineering drawings (PDF, DXF, scans) - extract title block, dimensions, BOM, revisions and notes, then run a design review against drafting standards.
---
# Engineering drawing

## Extract (check and complete the deterministic extraction)
1. **Title block**: drawing number, title, revision, scale, sheet (n of m), size, date, units,
   projection (first/third angle), general tolerance, material, finish, mass, drawn / checked / approved.
   Use `read_section(file_id, "title_block")` and the page image. Fix wrong values with `set_field`.
2. **Dimensions**: nominal, tolerance, fits (H7/g6), threads (M8x1.25), radii, chamfers, angles,
   surface roughness (Ra). Add important ones the regex missed with `add_items(section="dimensions")`.
3. **BOM / parts list** (assemblies): item, part number, description, material, quantity.
4. **Revision table**: revision, description, date, author.
5. **Notes**: numbered general notes (finish, treatment, marking, inspection).

## Review checklist (record findings with evidence IDs)
- Title block complete and consistent (ISO 7200 / ASME Y14.1). Revision in title block = latest row of the revision table.
- Every dimension has a tolerance or a general tolerance note applies (ISO 2768-m/f/c, ISO 22081, ASME Y14.5).
- Fits and threads fully specified (ISO 286, ISO 965). Thread callouts complete (size, pitch if fine, depth for blind holes).
- Units and projection symbol stated. Scale plausible.
- Material and surface treatment specified for parts; referenced standards exist and fit the material.
- Assemblies: every balloon has a BOM line; no duplicate item numbers; quantities > 0; part numbers look valid.
- Manufacturability: very tight tolerances on non-functional features, missing edge break / deburr note, impossible
  combinations (e.g. galvanising after precision fits, which closes up tolerances).
- Approvals missing on a drawing that looks released.

Severity guide: **critical** = could produce the wrong part or wrong revision; **major** = cannot be manufactured or
inspected unambiguously; **minor** = drafting quality; **info** = suggestion.

## Graph links
drawing → has_revision, made_of (material), references_standard, contains_part (with qty); part → supplied_by (supplier) when known.

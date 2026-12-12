---
name: image
description: Playbook for images and photos (scanned drawings, photos of parts, whiteboards, screenshots) - describe what it shows and extract any readable text or data.
---
# Image

1. Look at the attached image. Say what it is: a scanned drawing, a photo of a part or nameplate, a chart,
   a whiteboard, a screenshot, a document photo.
2. If it is a **drawing scan**, re-classify as `engineering_drawing` and follow that playbook, reading the title block
   and dimensions from the image. Cite the text evidence if any, otherwise the file's first evidence ID, and set
   confidence to reflect how legible the image is.
3. If it is a **nameplate or label**: record manufacturer, model, serial, ratings as key facts.
4. If it is a **chart or table**: record the main values as key facts.
5. Flag illegible or cropped content as a finding (category `data_quality`) rather than guessing.

# ScanSnap Pi

ScanSnap Pi turns a Raspberry Pi and a USB-connected ScanSnap into a document scanner that creates searchable PDFs.

## Language

**Published release**

A version of ScanSnap Pi available as a prebuilt image for users to install.

**Pi deployment**

An instance of ScanSnap Pi installed on a particular Raspberry Pi. Its scan queue, scan settings, and credentials belong to that Pi and persist when the running container is replaced.

**Development deployment**

A **Pi deployment** built from a developer’s working checkout so it can include changes ahead of a **Published release**.

**Scan mode**

The scan profile setting for color, grayscale, black and white, or automatic selection of the **Page mode**.

**Page mode**

How a page is represented in the PDF: color, grayscale, or black and white. In automatic **Scan mode**, each page can have its own **Page mode**.

**Paper smoothing**

Turning the texture and shading of paper, including fold creases and the shading along the sheet edges, into a plain, even background while preserving visible page content. White paper becomes white; colored paper keeps its tone. Always applied to the **Page image**.

**Show-through**

Faint content from the reverse side of thin paper that is visible on the scanned side. Removed from the **Page image** as part of a clean scan.

**Paper crop**

Trimming a scanned page to the edges of the physical sheet and straightening it, so the page keeps the sheet's real size and the scanner background disappears. Done by the scanner backend during capture.
_Avoid_: content crop

**Page image**

The cleaned image of a page that a reader sees in the PDF.

**OCR image**

An image derived from a page only for text recognition. It is never shown or stored in the PDF.

**Storage level**

The scan profile setting that trades file size against image detail: compact, balanced or maximum.

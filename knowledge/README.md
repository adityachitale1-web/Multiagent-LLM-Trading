# Navtark knowledge base

Markdown files in this folder are loaded into the app's vector index (backend/knowledge.py) on start.
Each `## ` heading starts a passage; the line under the file's `# ` title may name the kind and source:

    kind: playbook | policy | filing | rules
    source: where the text comes from

Add your own files here, or add text in the app (Oversight, Knowledge tab), which saves to
data/knowledge/added.json. Company filings are not bundled: paste the parts of an annual report or
results release you want the desk to use, with its link as the source.

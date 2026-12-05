# 1-Minute Quick Demo

Start the local demo stack, including the worker, and sign in to the Smart Audit Launchpad. See [local setup](../README.md) for the startup commands. These files contain fictional business records.

1. **Compare certificate dates.** Select `ISO-9001-QMS` and drag [the ISO 9001 certificate](01_Apex_ISO9001_Certificate_2026.pdf) and [the qualification summary](02_Apex_Supplier_Qualification_Summary.xlsx) into the same upload area. Click **开始智能合规审查**. In the completed run, look for the conflicting **Valid Until** values for `ISO-9001-2026-8812`. The certificate says `2027-03-01` and the workbook says `2026-03-01`.
2. **Review contract terms.** Start a second audit with `CONTRACT-RISK` and drop in [the draft procurement contract](03_Master_Procurement_Contract_Draft.docx). Click **开始智能合规审查**. In the completed run, review the delivery and acceptance terms, liquidated damages cap and carve-out, IP ownership, unilateral termination, and confidentiality provisions alongside the cited source text.

You can queue both reviews from the Launchpad. Results appear after the worker finishes parsing and auditing the files.

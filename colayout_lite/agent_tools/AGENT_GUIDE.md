# CoLayout API maintenance

Live tools discovery and `contract.py` define supported arguments. See `docs/en/api.md` in the source repository and `docs/API.md` in the layout-agent folder.

All edits share the human Editor. Cooperative workspace actions (`create_region`, `dissolve_region`, `sync_regions`, `pull`, `sync`), `release_region(sync_to_virtuoso=True)`, and `inspect_region(kind="parasitics")` invoke the shared Editor, Adapter, and domain services. Use scoped claims, preserve request identity after timeout, and require local and server evidence for done.

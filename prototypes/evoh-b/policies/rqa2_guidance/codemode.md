## Evidence files

Evidence files in this repository (application logs, profiles such as `.jfr` recordings, test reports) can be large. Analyze them before you edit code: use the `execute` tool with a script that loads them with `tools.evoh.sources({ sources: [...] })`, splits them and calls `llm(prompt, { model: "{{rlm_sub}}" })` on the relevant parts.

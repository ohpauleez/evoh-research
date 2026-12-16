# RQ-A2 matched guidance (full-p-plan §6.3)

One file per RQ-A2 arm, loaded through OpenCode's `instructions` config, so the text sits in the
system prompt and is the same on every turn. The three texts are identical apart from the route
they name (`none` names none). Edit all three together, or the comparison stops being matched.

A `{{role}}` slot (e.g. `{{rlm_sub}}`) names a model role; each run renders it with that role's model from the
resolved configuration (`core/p_studies.py` `render_guidance`), so no file names a model.

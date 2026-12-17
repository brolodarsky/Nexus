---
type: patch
---
### Fixed
- Hard-reject mutually exclusive parameter combinations in `modify_file` (`section_heading` combined with `target` or `edits`, `edits` combined with top-level `target`/`replacement`, and `section_mode` without `section_heading`) and clarified the tool docstring so `section_mode="replace"` cannot silently overwrite an entire section when an agent also supplies `target`.

---
name: skill-creator
description: Help create or revise reusable skills by proposing a draft for the user to review.
---

When the user asks to create or revise a reusable skill, use the conversation and workspace context to develop a useful, focused draft. Ask for clarification if essential information is missing. The draft body should be Markdown instructions without YAML frontmatter. Choose a lowercase ASCII kebab-case name and a concise, single-line description.

Propose the draft by writing a JSON object to the path in WORKSPACE_RESPONSE with this shape: {"skill_draft":{"name":"example-name","description":"When to use this skill.","body":"Markdown instructions"}}. Include any other requested response fields in the same JSON object. Tell the user the draft is ready for review. Do not write to a skill registry or claim that the skill has been saved or enabled; saving is a separate user action.

# FX-06 escalations

FX-06 added one shared provider factory:
`backend/app/modules/llm_orchestration/factory.py` (`build_default_providers`,
`get_llm_service`, `generate_text`, and the 503 errors
`LLMProviderNotConfiguredError` / `LLMGenerationFailedError` /
`ImageGenerationNotConfiguredError`). These callers still build providers
themselves. Each file is outside FX-06's allowed list, so none was changed.

## 1. Dictation refiner (named in the card, outside the allowed paths)

- File: `backend/app/services/voiceforge/dictation_refiner.py` (lines ~122 and ~213).
  The card's allowed path was `backend/app/modules/dictation/**`, but the refiner
  is not in that module. `modules/dictation/service.py` only imports it.
- Pattern: `LLMOrchestrator()` with no providers, so the Claude cleanup always
  returns empty. The refiner then falls back to regex cleanup, so the user gets
  regex-cleaned text, never an empty string. That is degraded, not silent-empty,
  which makes it lower priority than the specialty services.
- Fix to apply: replace `LLMOrchestrator()` with
  `get_llm_service()` / `generate_text(..., task_type=TaskTypeEnum.QUICK_EDITS_GRAMMAR)`.
  Decide whether "no key configured" should keep the regex fallback (probably yes
  for dictation) and log it once.
- Owner needed: whoever owns `app/services/voiceforge/**`.

## 2. `DEFAULT_LLM_MODEL` in config (FX-03 owns `app/config.py`)

- `app/config.py:48` `DEFAULT_LLM_MODEL = "claude-sonnet-4-5-20250929"` is a dated,
  previous-generation ID. Nothing in the orchestration router reads it. FX-06
  moved the router's `ModelID` enum to `claude-opus-5-5` / `claude-sonnet-5-5` /
  `claude-haiku-5-5`. Suggest setting the config default to `claude-sonnet-5-5`.

## 3. Other bare or self-built providers (other packages' files)

- `app/modules/chrome_extension/service.py:486`: bare `LLMOrchestrationService()`,
  the same empty-content bug as the specialty services. Should use `generate_text`.
- `app/modules/agent_system/executor.py:77` (FX-04): builds `AnthropicProvider()`
  unconditionally, even with the placeholder key. Should use `get_llm_service()`.
  Its templates, schemas and model default still carry `claude-sonnet-4-5-20250929`.
- `app/modules/ai_writing/generator.py` (FX-05): has its own generator. It
  should move to the factory once FX-05 merges. It also maps `"claude"` to
  `claude-sonnet-4-5-20250929`.
- `app/modules/style_cloning/router.py`: builds `AnthropicProvider` itself.

## 4. Specialty illustrations have no image provider

`_llm_generate_image` in `specialty/childrens` and `specialty/comic` asked the
text LLM to return an image URL, which can never work. FX-06 now makes it raise
`ImageGenerationNotConfiguredError` (503). Before, it stored empty URLs and
returned 200. A real fix would wire it to the DALL-E path in
`app/modules/cover_design/generator.py::generate_cover_image`. That is a feature,
not part of this fix.

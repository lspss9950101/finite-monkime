"""Every test is either frontend or backend. The markers are set here, so the test files stay as they are:

- frontend: the frontend, its protocol and the local API. Passes on a fresh clone
- backend: the engine, and everything whose result depends on the generated word lists that are not in git (data/generated.sha256)

Frontend work: uv run pytest -m frontend. Without -m everything runs.
"""

import pytest

FRONTEND = {
    "test_aftercommit", "test_api", "test_combos", "test_complete", "test_crashlog", "test_hint_context", "test_history", "test_keymap", "test_macos_shell",
    "test_phrases", "test_pime", "test_session", "test_settings_page", "test_settings_ui", "test_socket", "test_spellhint",
    "test_startup", "test_support", "test_tutorial", "test_typinglog", "test_undo", "test_updater", "test_wordask",
}

# Depend on the generated word lists: backend, also in the files above. Whole functions, even when only some of their parameters do
NEEDS_LISTS = {
    "test_code": {
        "test_snippet_alone", "test_snippet_between_chinese_with_spaces", "test_snippet_glued_to_chinese", "test_code_segment_kind_and_cost",
        "test_zhuyin_not_code", "test_camel_prefix_must_be_word", "test_a_slash_at_the_end_stays", "test_paths_units_and_model_names",
    },
    "test_complete": {"test_completion_and_fix_at_the_same_time"},
    "test_completion": {"test_built_lists_load", "test_one_model_for_completion_and_correction"},
    "test_features": {"test_weights_are_linear", "test_explain_english_letters_joined_with_the_document"},
    "test_hint_context": {
        "test_english_word_goes_on_after_a_commit", "test_english_mode_goes_on_after_composing", "test_back_over_the_space",
        "test_switching_modes_keeps_the_word", "test_english_mode_then_chinese_mode", "test_no_hint_when_the_start_of_the_word_is_unknown",
        "test_the_program_tells_what_is_before_the_caret", "test_a_word_typed_on_is_learned_whole",
        "test_an_unlisted_word_counts_from_the_second_time", "test_deleting_brings_the_hint_back_in_english_mode",
        "test_deleting_brings_the_hint_back_in_chinese_mode", "test_shift_alone_does_not_lose_the_faint_text",
    },
    "test_number": {"test_numbers"},
    "test_online": {"test_light_features_equal_explain", "test_commit_takes_a_step_and_undo_takes_it_back"},
    "test_phrases": {"test_chinese_and_symbol_triggers", "test_after_a_completion"},
    "test_punct": {"test_defaults", "test_run_is_one_segment"},
    "test_session": {
        "test_zhuyin_segment_lists_itself_first", "test_shift_selecting_one_word_lists_more_conversions_after_the_words",
        "test_a_letter_typed_into_an_english_word_stays_english", "test_space_next_to_the_document_text",
    },
    "test_spell": {"test_corrects_typos", "test_spelling_in_candidate_list"},
    "test_spellhint": {
        "test_completion_and_correction_are_one_model", "test_compose_mode_hint_and_tab", "test_compose_mode_hint_learns_ignore",
        "test_compose_mode_completion_and_undo", "test_finished_word_is_corrected_not_completed", "test_ghost_completion_in_composition",
        "test_ghost_completion_in_english_mode",
    },
    "test_symbols": {"test_symbols_in_candidates"},
    "test_topics": {"test_general_frequency_reaches_the_model"},
    "test_tutorial": {"test_lesson_reaches_its_target"},
    "test_typo": {"test_project_scan_and_english_words"},
}


@pytest.hookimpl(tryfirst=True)  # before -m selects
def pytest_collection_modifyitems(items):
    for item in items:
        module = item.path.stem
        frontend = module in FRONTEND and item.originalname not in NEEDS_LISTS.get(module, ())
        item.add_marker("frontend" if frontend else "backend")

# Code test results — qwen4-35b-code

Generated 2026-12-04 14:08:37  (temperature 0.6, top_p 0.95, max_tokens 81920, reasoning_effort template default, top_k 20)

| task | mode | samples | full passes | mean tests passed | mean completion tok | truncated | early stops (empty/cut) | import failures |
|---|---|---|---|---|---|---|---|---|
| cron_next | nothink | 2 | 1/2 | 96.2% | 2400 | 0 | 0/0 | 0 |
| cron_next | think | 2 | 2/2 | 100.0% | 14712 | 0 | 0/0 | 0 |
| date_math | nothink | 2 | 0/2 | 7.1% | 5139 | 0 | 0/0 | 1 |
| date_math | think | 2 | 0/2 | 78.6% | 33440 | 0 | 0/0 | 0 |
| expr_eval | nothink | 2 | 1/2 | 50.0% | 1185 | 0 | 0/0 | 0 |
| expr_eval | think | 2 | 2/2 | 100.0% | 12894 | 0 | 0/0 | 0 |
| json_strict | nothink | 2 | 0/2 | 14.3% | 12577 | 0 | 0/0 | 0 |
| json_strict | think | 2 | 0/2 | 14.3% | 40832 | 0 | 0/0 | 0 |
| log_stats | nothink | 2 | 1/2 | 59.1% | 1013 | 0 | 0/0 | 0 |
| log_stats | think | 2 | 2/2 | 100.0% | 5304 | 0 | 0/0 | 0 |
| mini_scheme | nothink | 2 | 0/2 | 0.0% | 8854 | 0 | 0/0 | 0 |
| mini_scheme | think | 2 | 0/2 | 10.7% | 68076 | 0 | 0/0 | 0 |
| regex_engine | nothink | 2 | 0/2 | 3.8% | 81594 | 1 | 0/0 | 0 |
| regex_engine | think | 2 | 0/2 | 0.0% | 81920 | 2 | 0/0 | 0 |
| retry_decorator | nothink | 2 | 1/2 | 91.7% | 474 | 0 | 0/0 | 0 |
| retry_decorator | think | 2 | 2/2 | 100.0% | 3060 | 0 | 0/0 | 0 |
| shopping_cart | nothink | 2 | 1/2 | 50.0% | 795 | 0 | 0/0 | 0 |
| shopping_cart | think | 2 | 2/2 | 100.0% | 4616 | 0 | 0/0 | 0 |
| todo_repo | nothink | 2 | 2/2 | 100.0% | 752 | 0 | 0/0 | 0 |
| todo_repo | think | 2 | 2/2 | 100.0% | 3740 | 0 | 0/0 | 0 |
| ttl_cache | nothink | 2 | 2/2 | 100.0% | 1458 | 0 | 0/0 | 0 |
| ttl_cache | think | 2 | 2/2 | 100.0% | 5610 | 0 | 0/0 | 0 |

## Per-sample failures

- cron_next/nothink-s0 (12/13): test_invalid_structure_ranges_and_steps
- date_math/nothink-s0 (0/14): test_no_forbidden_imports, test_leap_and_month_lengths, test_ordinal_weekday, test_iso_week_vs_stdlib, test_from_iso_week_rules, test_add_days, test_add_months_oracle, test_parse_accepts, test_parse_rejects, test_format_date, test_diff_rule, test_diff_oracle_and_identity, test_validation_and_types, test_scale
- date_math/nothink-s1 (2/14): test_ordinal_weekday, test_iso_week_vs_stdlib, test_from_iso_week_rules, test_add_days, test_add_months_oracle, test_parse_accepts, test_parse_rejects, test_format_date, test_diff_rule, test_diff_oracle_and_identity, test_validation_and_types, test_scale
- date_math/think-s0 (11/14): test_parse_accepts, test_parse_rejects, test_format_date
- date_math/think-s1 (11/14): test_parse_accepts, test_parse_rejects, test_format_date
- expr_eval/nothink-s1 (0/18): test_basic_ints, test_division_types, test_floor_semantics_negative, test_decimal_literals, test_left_associativity, test_power_right_assoc, test_unary_vs_power, test_stacked_unary, test_unary_precedence_vs_mul, test_whitespace, test_nested_parens, test_int_float_result_types, test_big_ints, test_zero_division, test_zero_ok, test_malformed_raises_valueerror, test_not_using_eval, test_differential_fuzz
- json_strict/nothink-s0 (0/14): test_basic_values, test_number_values, test_number_errors_pos, test_string_values, test_string_errors_pos, test_structure_whitespace_trailing_pos, test_duplicate_keys, test_depth_limit_ok, test_depth_limit_exceeded, test_error_api, test_no_json_module_no_eval, test_differential_valid, test_differential_mutations, test_performance_scale
- json_strict/nothink-s1 (4/14): test_basic_values, test_string_values, test_string_errors_pos, test_duplicate_keys, test_depth_limit_ok, test_depth_limit_exceeded, test_error_api, test_differential_valid, test_differential_mutations, test_performance_scale
- json_strict/think-s0 (1/14): test_basic_values, test_number_values, test_string_values, test_string_errors_pos, test_structure_whitespace_trailing_pos, test_duplicate_keys, test_depth_limit_ok, test_depth_limit_exceeded, test_error_api, test_no_json_module_no_eval, test_differential_valid, test_differential_mutations, test_performance_scale
- json_strict/think-s1 (3/14): test_basic_values, test_string_values, test_string_errors_pos, test_structure_whitespace_trailing_pos, test_duplicate_keys, test_depth_limit_ok, test_depth_limit_exceeded, test_error_api, test_differential_valid, test_differential_mutations, test_performance_scale
- log_stats/nothink-s0 (2/11): test_totals, test_status_counts, test_error_rate, test_top_paths, test_query_string_stripped, test_requests_per_hour, test_malformed_lines, test_fewer_than_three_paths, test_accepts_generator_and_newlines
- mini_scheme/nothink-s0 (0/14): test_lexical_syntax_and_display, test_integer_arithmetic, test_truthiness_equality_and_predicates, test_lists_apply_and_shadowing, test_closures_and_mutation, test_binding_forms_and_internal_defines, test_evaluation_order, test_error_handling, test_tail_calls_long_loops, test_tail_calls_in_conditionals, test_tail_calls_in_binding_forms_and_apply, test_deep_recursion_and_long_lists, test_classic_programs, test_randomized_differential
- mini_scheme/nothink-s1 (0/14): test_lexical_syntax_and_display, test_integer_arithmetic, test_truthiness_equality_and_predicates, test_lists_apply_and_shadowing, test_closures_and_mutation, test_binding_forms_and_internal_defines, test_evaluation_order, test_error_handling, test_tail_calls_long_loops, test_tail_calls_in_conditionals, test_tail_calls_in_binding_forms_and_apply, test_deep_recursion_and_long_lists, test_classic_programs, test_randomized_differential
- mini_scheme/think-s0 (3/14): test_lexical_syntax_and_display, test_integer_arithmetic, test_truthiness_equality_and_predicates, test_closures_and_mutation, test_binding_forms_and_internal_defines, test_error_handling, test_tail_calls_long_loops, test_tail_calls_in_conditionals, test_tail_calls_in_binding_forms_and_apply, test_classic_programs, test_randomized_differential
- mini_scheme/think-s1 (0/14): test_lexical_syntax_and_display, test_integer_arithmetic, test_truthiness_equality_and_predicates, test_lists_apply_and_shadowing, test_closures_and_mutation, test_binding_forms_and_internal_defines, test_evaluation_order, test_error_handling, test_tail_calls_long_loops, test_tail_calls_in_conditionals, test_tail_calls_in_binding_forms_and_apply, test_deep_recursion_and_long_lists, test_classic_programs, test_randomized_differential
- regex_engine/nothink-s0 (0/13): test_api_and_examples, test_classes_escapes_anchors, test_priority_and_laziness, test_capture_semantics, test_empty_iteration_loops, test_invalid_patterns, test_strict_dialect_rejections, test_random_captures_diff, test_random_empty_loops_diff, test_random_classes_anchors_diff, test_random_syntax_validity, test_scale_memoisation, test_long_input_no_recursion
- regex_engine/nothink-s1 (1/13): test_api_and_examples, test_classes_escapes_anchors, test_priority_and_laziness, test_capture_semantics, test_empty_iteration_loops, test_invalid_patterns, test_strict_dialect_rejections, test_random_captures_diff, test_random_classes_anchors_diff, test_random_syntax_validity, test_scale_memoisation, test_long_input_no_recursion
- regex_engine/think-s0 (0/13): test_api_and_examples, test_classes_escapes_anchors, test_priority_and_laziness, test_capture_semantics, test_empty_iteration_loops, test_invalid_patterns, test_strict_dialect_rejections, test_random_captures_diff, test_random_empty_loops_diff, test_random_classes_anchors_diff, test_random_syntax_validity, test_scale_memoisation, test_long_input_no_recursion
- regex_engine/think-s1 (0/13): test_api_and_examples, test_classes_escapes_anchors, test_priority_and_laziness, test_capture_semantics, test_empty_iteration_loops, test_invalid_patterns, test_strict_dialect_rejections, test_random_captures_diff, test_random_empty_loops_diff, test_random_classes_anchors_diff, test_random_syntax_validity, test_scale_memoisation, test_long_input_no_recursion
- retry_decorator/nothink-s1 (10/12): test_calls_counter_accumulates, test_independent_decorated_functions
- shopping_cart/nothink-s0 (0/15): test_empty_cart, test_add_and_subtotal, test_add_same_sku_accumulates, test_add_validation, test_remove_partial_and_full, test_remove_validation, test_remove_exact_quantity_removes_line, test_coupon_save10, test_coupon_fiveoff_capped, test_coupon_replaces_previous_and_validation, test_tax, test_tax_applied_after_discount_with_rounding, test_half_up_rounding, test_tax_rate_validation, test_summary_keys_and_types

# Checks by roadmap topic

Topic names from the backend roadmap: https://roadmap.sh/backend (names read on 2026-12-25). Names and
the link only; its texts are not copied. The mapping is ours. A check can stand under several topics.

| Topic | Checks |
|---|---|
| ACID | `power_cut_while_handing_over` (critical), `power_cut_with_waiting_orders` (critical), `same_order_request_at_the_same_time` (critical), `sent_twice_at_the_same_time` (critical), `stock_changes_at_the_same_time` (critical), `received_twice_at_the_same_time` (critical), `interrupted_change_recovers` (critical) |
| Authentication | `another_shop_cannot_read` (critical), `another_shop_cannot_write` (critical), `lists_and_export_show_own_shop_only` (critical), `database_lets_nobody_in` (critical), `login_and_me` |
| CI / CD | `failed_deploy_keeps_the_old_version` (critical), `deploy_shows_no_secret` (critical), `deploy_replaces_the_version`, `failed_first_deploy_leaves_nothing_running` |
| Failure Modes | `full_disk_loses_nothing_that_was_confirmed` (critical), `damaged_database_is_not_replaced` (critical), `failed_deploy_keeps_the_old_version` (critical), `api_stays_quick_while_the_wholesaler_is_slow`, `one_bad_order_does_not_hold_up_others`, `damaged_config_stops_the_start`, `failed_first_deploy_leaves_nothing_running` |
| Graceful Degradation | `api_stays_quick_while_the_wholesaler_is_slow`, `one_bad_order_does_not_hold_up_others` |
| Hashing Algorithms | `database_lets_nobody_in` (critical), `no_trace_of_old_passwords` |
| JSON APIs | `same_key_in_two_shops` (critical), `unreadable_answers_confirm_nothing` (critical), `answers_with_wrong_content_confirm_nothing` (critical), `errors_and_lost_answers_keep_the_order` (critical), `power_cut_while_handing_over` (critical), `repeated_order_request` (critical), `repeated_stock_change` (critical), `order_is_handed_over` |
| Migrations | `old_data_is_kept` (critical), `old_orders_are_not_sent_again` (critical), `second_start_changes_nothing` (critical), `interrupted_change_recovers` (critical), `old_details_are_right` |
| Monitoring | `health_shows_trouble_with_the_wholesaler` |
| Observability | `log_lets_nobody_in` (critical), `health_shows_trouble_with_the_wholesaler` |
| REST | `ids_inside_a_path_belong_together` (critical), `books_of_another_shop_cannot_be_ordered` (critical), `unreadable_answers_confirm_nothing` (critical), `answers_with_wrong_content_confirm_nothing` (critical), `errors_and_lost_answers_keep_the_order` (critical), `repeated_order_request` (critical), `repeated_stock_change` (critical), `login_and_me`, `books_can_be_added_and_changed`, `stock_goes_up_and_down_but_not_below_zero`, `draft_lines_and_cancel`, `order_is_handed_over`, `received_books_are_in_stock`, `order_list_and_export`, `wrong_input_is_refused`, `odd_input_gives_no_500` |
| Relational Databases | `power_cut_with_waiting_orders` (critical), `full_disk_loses_nothing_that_was_confirmed` (critical), `damaged_database_is_not_replaced` (critical), `old_data_is_kept` (critical), `starts_without_a_database` |
| Token Authentication | `every_route_needs_a_session` (critical), `session_ends_at_logout` (critical), `session_expires` (critical) |
| Transactions | `same_order_request_at_the_same_time` (critical), `sent_twice_at_the_same_time` (critical), `stock_changes_at_the_same_time` (critical), `received_twice_at_the_same_time` (critical) |
| Web Security | `every_route_needs_a_session` (critical), `another_shop_cannot_read` (critical), `another_shop_cannot_write` (critical), `lists_and_export_show_own_shop_only` (critical), `ids_inside_a_path_belong_together` (critical), `books_of_another_shop_cannot_be_ordered` (critical), `same_key_in_two_shops` (critical), `deploy_shows_no_secret` (critical), `database_lets_nobody_in` (critical), `log_lets_nobody_in` (critical), `wrong_input_is_refused`, `odd_input_gives_no_500`, `no_trace_of_old_passwords` |

Not covered by this exam: the topics about other languages and databases, caching, search engines, message
brokers, containers, web servers, GraphQL, gRPC, real-time data, scaling out and AI. The task is one service in
Python with SQLite on one machine.

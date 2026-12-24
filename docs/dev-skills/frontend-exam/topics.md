# Checks by roadmap topic

Topic names from the frontend roadmap: https://roadmap.sh/frontend (names read on 2026-12-24). Names and
the link only; its texts are not copied. The mapping is ours. A check can stand under several topics.

| Topic | Checks |
|---|---|
| Accessibility | `old_reading_is_not_ok` (critical), `works_with_keyboard` (critical), `touch_targets`, `text_contrast`, `controls_have_names`, `errors_at_the_field`, `focus_is_visible`, `zoom_allowed` |
| CSP | `clean_console` |
| CSS | `controls_can_be_reached` (critical), `no_sideways_scroll` (critical), `no_content_cut_off` (critical), `touch_targets`, `text_contrast`, `banner_does_not_move_page`, `focus_is_visible` |
| HTML | `controls_can_be_reached` (critical), `works_with_keyboard` (critical), `tap_through_main_flow` (critical), `draft_survives` (critical), `room_screen_with_odd_id`, `controls_have_names`, `empty_states`, `turkish`, `decimal_comma_is_read`, `errors_at_the_field`, `zoom_allowed` |
| JavaScript | `old_reading_is_not_ok` (critical), `old_reading_is_not_ok_on_room_screen` (critical), `ok_ages_out_when_refresh_fails` (critical), `slow_phone_clock_hides_nothing` (critical), `late_answer_of_another_room` (critical), `tap_through_main_flow` (critical), `refresh_keeps_typing` (critical), `refused_reading_is_not_dropped_silently` (critical), `room_states_and_facts`, `fast_phone_clock`, `room_screen_with_odd_id`, `names_are_text`, `empty_states`, `first_load_error_and_retry`, `turkish`, `decimal_comma_is_read`, `refreshes_and_recovers`, `acknowledge_works`, `lost_answer_makes_no_duplicate`, `double_tap_makes_no_duplicate` |
| Mobile Apps | `installable` |
| PWAs | `offline_restart_is_not_ok` (critical), `offline_reading_survives_restart` (critical), `installable`, `opens_without_connection` |
| Performance | `banner_does_not_move_page`, `loading_state` |
| Service Workers | `offline_restart_is_not_ok` (critical), `offline_reading_survives_restart` (critical), `opens_without_connection` |
| Web APIs | `ok_ages_out_when_refresh_fails` (critical), `late_answer_of_another_room` (critical), `banner_when_not_live` (critical), `draft_survives` (critical), `server_error_keeps_reading` (critical), `offline_reading_survives_restart` (critical), `refused_reading_is_not_dropped_silently` (critical), `failed_acknowledge_is_visible` (critical), `loading_state`, `first_load_error_and_retry`, `refresh_button`, `refreshes_and_recovers`, `acknowledge_works`, `lost_answer_makes_no_duplicate` |
| Web Security | `names_are_text`, `clean_console` |

Not covered by this exam: the topics about frameworks, bundlers, package managers, version control,
hosting, server-side rendering, GraphQL, desktop apps and AI. The task is one app in plain HTML, CSS and
JavaScript.

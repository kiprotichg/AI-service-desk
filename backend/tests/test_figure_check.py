"""Answers must only use figures the ERP lookups returned (or a correct written-out sum)."""
import decimal

from app.services.figure_check import known_figures, unknown_figures

CONTRACT = {"found": True, "contract": {"contract_no": "SC90011"},
            "lines": [{"service_item_no": "SI9001", "line_amount": 45000},
                      {"service_item_no": "SI9003", "line_amount": decimal.Decimal("3500.00")}],
            "line_count": 2, "lines_total_amount": 48500}


def test_a_made_up_total_is_caught():
    answer = ("Contract SC90011 covers 2 service items:\n1. Guard post (SI9001), 48,500.\n"
              "2. Alarm (SI9003), 3,500.\nThe total for the lines is 52,000.")
    assert unknown_figures(answer, [CONTRACT]) == ["52,000"]


def test_figures_from_the_data_pass():
    answer = ("SC90011 covers 2 items: SI9001 at 45,000 and SI9003 at 3,500.00, "
              "48,500 in total (as of 2026-07-31, 14:30; 31/07/2026).")
    assert unknown_figures(answer, [CONTRACT]) == []


def test_written_out_calculations_are_checked():
    assert unknown_figures("45,000 - 3,500 = 41,500 more for the guard post.", [CONTRACT]) == []
    assert unknown_figures("45,000 + 3,500 = 49,000", [CONTRACT]) == ["49,000"]
    assert unknown_figures("2 × 45,000 = 90,000", [CONTRACT]) == []
    assert unknown_figures("12,345 + 3,500 = 15,845", [CONTRACT]) == ["12,345", "15,845"]   # unknown input


def test_counts_years_question_numbers_and_signs_are_not_amounts():
    assert unknown_figures("3 contracts in 2026, over 12 months.", [{}]) == []
    assert unknown_figures("Over 250,000 as you asked.", [{}], question="over 250,000?") == []
    assert unknown_figures("Change: −668,345.49 (down from 668,345.49).",
                           [{"profit_change": -668345.49}]) == []
    assert unknown_figures("Margin 39.7%, rate 40%.", [{"margin_percent": 39.7, "rate": 0.4}]) == []


def test_numbers_inside_text_and_codes():
    assert {45000.0, 3500.0, 48500.0} <= known_figures([CONTRACT])
    assert 1200.5 in known_figures([{"note": "invoiced 1,200.50 in June"}])
    assert unknown_figures("Customer C90001, item SI9001.", [{}]) == []

"""
Tests for restocking API endpoints.
"""
import re
from datetime import datetime

import pytest

import mock_data

# Priority order when the budget covers everything: increasing trend first, then
# stable, then decreasing; within a trend, highest demand growth first.
EXPECTED_PRIORITY = [
    "WDG-001", "GSK-203", "FLT-405",                            # increasing
    "BRG-102", "SNR-420", "CTL-330", "VLV-506", "PSU-501",      # stable
    "MTR-304",                                                  # decreasing
]


@pytest.fixture(autouse=True)
def clear_restock_orders():
    """Submitted orders live in a module-level list; reset it so tests stay independent."""
    mock_data.restock_orders.clear()
    yield
    mock_data.restock_orders.clear()


def recommend(client, budget):
    response = client.get(f"/api/restocking/recommendations?budget={budget}")
    assert response.status_code == 200
    return response.json()


def order_lines(recommendation):
    return [{"sku": i["sku"], "quantity": i["quantity"]} for i in recommendation["items"]]


class TestDemandForecastRestockFields:
    """The demand forecast carries the data restocking depends on."""

    def test_demand_forecasts_have_restock_fields(self, client):
        """Test that every forecast has unit cost, lead time and supplier."""
        response = client.get("/api/demand")
        assert response.status_code == 200

        for forecast in response.json():
            assert isinstance(forecast["unit_cost"], (int, float))
            assert forecast["unit_cost"] > 0
            assert isinstance(forecast["lead_time_days"], int)
            assert forecast["lead_time_days"] > 0
            assert isinstance(forecast["supplier"], str)
            assert forecast["supplier"]


class TestRestockingRecommendations:
    """Test suite for GET /api/restocking/recommendations."""

    def test_get_recommendations_structure(self, client):
        """Test the response shape and field types."""
        data = recommend(client, 50000)

        for field in ["budget", "full_restock_cost", "total_cost", "remaining_budget",
                      "max_lead_time_days", "items"]:
            assert field in data
        assert isinstance(data["items"], list)
        assert len(data["items"]) > 0

        item = data["items"][0]
        for field in ["sku", "name", "trend", "current_demand", "forecasted_demand",
                      "growth_percent", "unit_cost", "quantity", "line_total",
                      "lead_time_days", "supplier", "is_partial"]:
            assert field in item
        assert isinstance(item["quantity"], int)
        assert isinstance(item["is_partial"], bool)

    @pytest.mark.parametrize("budget", [0, 8, 100, 5000, 50000, 200000])
    def test_recommendation_totals_calculation(self, client, budget):
        """Test that totals add up and never exceed the budget."""
        data = recommend(client, budget)

        assert data["total_cost"] <= budget
        assert abs(data["remaining_budget"] - (budget - data["total_cost"])) < 0.01
        assert abs(data["total_cost"] - sum(i["line_total"] for i in data["items"])) < 0.01
        for item in data["items"]:
            assert abs(item["line_total"] - item["quantity"] * item["unit_cost"]) < 0.01

    def test_recommendation_quantities_within_forecast(self, client):
        """Test that quantities are positive, capped at forecast, and flagged when partial."""
        data = recommend(client, 50000)

        for item in data["items"]:
            assert 0 < item["quantity"] <= item["forecasted_demand"]
            assert item["is_partial"] == (item["quantity"] < item["forecasted_demand"])

    def test_recommendation_priority_order(self, client):
        """Test that a budget covering everything lists items in priority order."""
        data = recommend(client, 1_000_000)
        assert [i["sku"] for i in data["items"]] == EXPECTED_PRIORITY

    def test_recommendation_full_budget_covers_everything(self, client):
        """Test that a budget equal to the full restock cost fills every item exactly."""
        full_cost = recommend(client, 0)["full_restock_cost"]
        data = recommend(client, full_cost)

        assert len(data["items"]) == len(EXPECTED_PRIORITY)
        assert all(not i["is_partial"] for i in data["items"])
        assert data["remaining_budget"] == 0

    def test_full_restock_cost_matches_demand_data(self, client):
        """Test full_restock_cost equals forecast quantity x unit cost, regardless of budget."""
        forecasts = client.get("/api/demand").json()
        expected = sum(f["forecasted_demand"] * f["unit_cost"] for f in forecasts)

        for budget in [0, 50000]:
            assert abs(recommend(client, budget)["full_restock_cost"] - expected) < 0.01

    def test_recommendation_uses_leftover_budget_greedily(self, client):
        """Test that any item not fully covered costs more per unit than what's left."""
        data = recommend(client, 50000)
        recommended = {i["sku"]: i["quantity"] for i in data["items"]}

        for forecast in client.get("/api/demand").json():
            if recommended.get(forecast["item_sku"], 0) < forecast["forecasted_demand"]:
                assert forecast["unit_cost"] > data["remaining_budget"]

    def test_recommendation_zero_budget(self, client):
        """Test that a zero budget recommends nothing."""
        data = recommend(client, 0)
        assert data["items"] == []
        assert data["total_cost"] == 0
        assert data["max_lead_time_days"] == 0

    def test_recommendation_budget_below_cheapest_item(self, client):
        """Test that a budget below the cheapest unit cost recommends nothing."""
        assert recommend(client, 8)["items"] == []

    def test_recommendation_budget_exactly_one_unit(self, client):
        """Test that a budget equal to the cheapest unit cost buys exactly one unit."""
        data = recommend(client, 8.25)
        assert [(i["sku"], i["quantity"]) for i in data["items"]] == [("FLT-405", 1)]
        assert data["remaining_budget"] == 0

    def test_recommendation_max_lead_time_calculation(self, client):
        """Test max_lead_time_days is the longest lead time among recommended items."""
        data = recommend(client, 50000)
        assert data["max_lead_time_days"] == max(i["lead_time_days"] for i in data["items"])

    @pytest.mark.parametrize("query", [
        "", "?budget=-1", "?budget=abc", "?budget=inf", "?budget=1e308", "?budget=20000000",
    ])
    def test_recommendation_invalid_budget(self, client, query):
        """Test that missing, negative, non-numeric, infinite or oversized budgets are rejected."""
        response = client.get(f"/api/restocking/recommendations{query}")
        assert response.status_code == 422


class TestRestockingOrders:
    """Test suite for POST/GET /api/restocking/orders."""

    def test_get_restock_orders_starts_empty(self, client):
        """Test that no restock orders exist before any are submitted."""
        response = client.get("/api/restocking/orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_restock_order(self, client):
        """Test submitting the recommended items creates a Submitted order."""
        rec = recommend(client, 50000)
        response = client.post("/api/restocking/orders",
                               json={"budget": 50000, "items": order_lines(rec)})
        assert response.status_code == 201

        order = response.json()
        assert re.match(r"^RST-\d{4}-\d{4}$", order["order_number"])
        assert order["status"] == "Submitted"
        assert order["budget"] == 50000
        assert len(order["items"]) == len(rec["items"])
        for item in order["items"]:
            for field in ["sku", "name", "quantity", "unit_cost", "line_total",
                          "lead_time_days", "supplier"]:
                assert field in item

    def test_restock_order_totals_and_lead_time_calculation(self, client):
        """Test order total, lead time (= slowest item) and expected delivery date."""
        rec = recommend(client, 50000)
        order = client.post("/api/restocking/orders",
                            json={"budget": 50000, "items": order_lines(rec)}).json()

        assert abs(order["total_value"] - rec["total_cost"]) < 0.01
        assert abs(order["total_value"] - sum(i["line_total"] for i in order["items"])) < 0.01
        assert order["lead_time_days"] == max(i["lead_time_days"] for i in order["items"])

        submitted = datetime.fromisoformat(order["submitted_date"])
        expected = datetime.fromisoformat(order["expected_delivery"])
        assert (expected - submitted).days == order["lead_time_days"]
        assert "T" in order["expected_delivery"]

    def test_restock_order_ignores_client_prices(self, client):
        """Test that the server prices lines from forecast data, not the request."""
        response = client.post("/api/restocking/orders", json={
            "budget": 1000,
            "items": [{"sku": "WDG-001", "quantity": 10, "unit_cost": 0.01}],
        })
        assert response.status_code == 201

        order = response.json()
        assert order["items"][0]["unit_cost"] == 24.99
        assert abs(order["total_value"] - 249.90) < 0.01

    def test_restock_order_appears_in_list_newest_first(self, client):
        """Test submitted orders are listed newest first with sequential numbers."""
        for qty in [1, 2]:
            response = client.post("/api/restocking/orders", json={
                "budget": 1000, "items": [{"sku": "FLT-405", "quantity": qty}],
            })
            assert response.status_code == 201

        data = client.get("/api/restocking/orders").json()
        year = datetime.now().year
        assert [o["order_number"] for o in data] == [f"RST-{year}-0002", f"RST-{year}-0001"]

    def test_restock_order_unknown_sku(self, client):
        """Test that an unknown SKU is rejected."""
        response = client.post("/api/restocking/orders", json={
            "budget": 1000, "items": [{"sku": "NOPE-999", "quantity": 1}],
        })
        assert response.status_code == 400
        assert "NOPE-999" in response.json()["detail"]

    def test_restock_order_duplicate_sku(self, client):
        """Test that the same SKU twice in one order is rejected."""
        response = client.post("/api/restocking/orders", json={
            "budget": 1000,
            "items": [{"sku": "FLT-405", "quantity": 1}, {"sku": "FLT-405", "quantity": 2}],
        })
        assert response.status_code == 400
        assert "duplicate" in response.json()["detail"].lower()

    def test_restock_order_over_budget(self, client):
        """Test that an order costing more than the budget is rejected."""
        response = client.post("/api/restocking/orders", json={
            "budget": 100, "items": [{"sku": "MTR-304", "quantity": 1}],
        })
        assert response.status_code == 400
        assert "exceeds budget" in response.json()["detail"].lower()

    @pytest.mark.parametrize("payload", [
        {"budget": 1000, "items": [{"sku": "FLT-405", "quantity": 0}]},
        {"budget": 1000, "items": [{"sku": "FLT-405", "quantity": -5}]},
        {"budget": 1000, "items": []},
        {"items": [{"sku": "FLT-405", "quantity": 1}]},
        {"budget": -1, "items": [{"sku": "FLT-405", "quantity": 1}]},
        {"budget": 1e308, "items": [{"sku": "FLT-405", "quantity": 1}]},
    ])
    def test_restock_order_invalid_payload(self, client, payload):
        """Test that bad quantities, empty items and bad budgets fail validation."""
        response = client.post("/api/restocking/orders", json=payload)
        assert response.status_code == 422

    def test_restock_order_quantity_above_forecast(self, client):
        """Test that a line can't order more than its forecasted demand, even with budget to spare."""
        response = client.post("/api/restocking/orders", json={
            "budget": 5_000_000, "items": [{"sku": "FLT-405", "quantity": 951}],
        })
        assert response.status_code == 400
        assert "FLT-405" in response.json()["detail"]

    def test_rejected_order_is_not_stored(self, client):
        """Test that a failed submission leaves the order list unchanged."""
        client.post("/api/restocking/orders", json={
            "budget": 1, "items": [{"sku": "MTR-304", "quantity": 1}],
        })
        assert client.get("/api/restocking/orders").json() == []

    def test_restock_orders_kept_separate_from_mock_orders(self, client):
        """Test that submitting a restock order doesn't change /api/orders or /api/demand."""
        orders_before = client.get("/api/orders").json()
        demand_before = client.get("/api/demand").json()

        client.post("/api/restocking/orders", json={
            "budget": 1000, "items": [{"sku": "FLT-405", "quantity": 1}],
        })

        assert client.get("/api/orders").json() == orders_before
        assert client.get("/api/demand").json() == demand_before

"""
Tests for restocking API endpoints (recommendations and submitted orders).
"""
import pytest

import main


@pytest.fixture(autouse=True)
def clear_restock_orders():
    """Submitted orders live in a module-level list; empty it so tests stay independent."""
    main.restock_orders.clear()
    yield
    main.restock_orders.clear()


class TestRestockRecommendationEndpoints:
    """Test suite for budget-based restocking recommendations."""

    def test_get_recommendations_structure(self, client):
        """Test the shape of a recommendations response."""
        response = client.get("/api/restocking/recommendations?budget=5000")
        assert response.status_code == 200

        data = response.json()
        assert isinstance(data, dict)
        for field in ["budget", "items", "total_cost", "remaining_budget",
                      "lead_time_days", "full_restock_cost"]:
            assert field in data
        assert len(data["items"]) > 0

        item = data["items"][0]
        for field in ["sku", "name", "trend", "current_demand", "forecasted_demand",
                      "demand_gap", "recommended_quantity", "unit_cost", "line_total",
                      "lead_time_days"]:
            assert field in item
        assert isinstance(item["recommended_quantity"], int)
        assert isinstance(item["unit_cost"], (int, float))

    def test_recommendations_zero_budget(self, client):
        """Test that a zero budget recommends nothing."""
        response = client.get("/api/restocking/recommendations?budget=0")
        assert response.status_code == 200

        data = response.json()
        assert data["items"] == []
        assert data["total_cost"] == 0
        assert data["lead_time_days"] == 0

    def test_recommendations_default_budget_is_zero(self, client):
        """Test that omitting the budget behaves like a zero budget."""
        response = client.get("/api/restocking/recommendations")
        assert response.status_code == 200
        assert response.json()["items"] == []

    def test_recommendations_negative_budget_rejected(self, client):
        """Test that a negative budget is a validation error."""
        response = client.get("/api/restocking/recommendations?budget=-1")
        assert response.status_code == 422

    def test_recommendations_stay_within_budget(self, client):
        """Test that the recommended total never exceeds the budget."""
        for budget in [1, 50, 999.99, 2500, 7000, 100000]:
            data = client.get(f"/api/restocking/recommendations?budget={budget}").json()

            assert data["total_cost"] <= budget + 0.001
            line_sum = sum(item["line_total"] for item in data["items"])
            assert abs(data["total_cost"] - line_sum) < 0.01
            assert abs(data["total_cost"] + data["remaining_budget"] - budget) < 0.01

    def test_recommendations_line_total_calculation(self, client):
        """Test that each line total is quantity times unit cost."""
        data = client.get("/api/restocking/recommendations?budget=5000").json()

        for item in data["items"]:
            assert abs(item["line_total"] - item["recommended_quantity"] * item["unit_cost"]) < 0.01

    def test_recommendations_ranked_by_demand_gap(self, client):
        """Test that items are ordered by demand gap, largest first."""
        data = client.get("/api/restocking/recommendations?budget=100000").json()

        gaps = [item["demand_gap"] for item in data["items"]]
        assert gaps == sorted(gaps, reverse=True)

    def test_recommendations_quantity_never_exceeds_gap(self, client):
        """Test that quantities are positive and capped at the demand gap."""
        data = client.get("/api/restocking/recommendations?budget=3000").json()

        for item in data["items"]:
            assert 0 < item["recommended_quantity"] <= item["demand_gap"]
            assert item["demand_gap"] == item["forecasted_demand"] - item["current_demand"]

    def test_recommendations_full_budget_covers_every_gap(self, client):
        """Test that the full restock cost buys every item with rising demand in full."""
        full_cost = client.get("/api/restocking/recommendations").json()["full_restock_cost"]
        assert full_cost > 0

        data = client.get(f"/api/restocking/recommendations?budget={full_cost}").json()
        forecasts = client.get("/api/demand").json()
        expected_skus = {
            f["item_sku"] for f in forecasts if f["forecasted_demand"] > f["current_demand"]
        }

        assert {item["sku"] for item in data["items"]} == expected_skus
        for item in data["items"]:
            assert item["recommended_quantity"] == item["demand_gap"]
        assert abs(data["total_cost"] - full_cost) < 0.01
        assert abs(data["remaining_budget"]) < 0.01

    def test_recommendations_exclude_falling_demand(self, client):
        """Test that items whose demand is not rising are never recommended."""
        forecasts = client.get("/api/demand").json()
        not_rising = {
            f["item_sku"] for f in forecasts if f["forecasted_demand"] <= f["current_demand"]
        }
        data = client.get("/api/restocking/recommendations?budget=1000000").json()

        assert not_rising.isdisjoint(item["sku"] for item in data["items"])

    def test_recommendations_partial_quantity_when_budget_is_short(self, client):
        """Test that a budget too small for the top item's full gap buys part of it."""
        top = client.get("/api/restocking/recommendations?budget=1000000").json()["items"][0]
        budget = top["unit_cost"] * 2.5

        data = client.get(f"/api/restocking/recommendations?budget={budget}").json()
        first = data["items"][0]

        assert first["sku"] == top["sku"]
        assert first["recommended_quantity"] == 2

    def test_recommendations_lead_time_is_slowest_item(self, client):
        """Test that the overall lead time is the longest item lead time."""
        data = client.get("/api/restocking/recommendations?budget=100000").json()

        assert data["lead_time_days"] == max(item["lead_time_days"] for item in data["items"])


class TestRestockOrderEndpoints:
    """Test suite for submitting and listing restocking orders."""

    def test_get_restock_orders_empty(self, client):
        """Test that no orders exist before one is submitted."""
        response = client.get("/api/restocking/orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_restock_order(self, client):
        """Test submitting a restocking order."""
        response = client.post("/api/restocking/orders", json={
            "items": [{"sku": "WDG-001", "quantity": 10}, {"sku": "GSK-203", "quantity": 20}],
            "budget": 1000
        })
        assert response.status_code == 201

        order = response.json()
        for field in ["id", "order_number", "items", "status", "order_date",
                      "expected_delivery", "lead_time_days", "total_cost", "budget"]:
            assert field in order
        assert order["status"] == "Submitted"
        assert order["order_number"].startswith("RST-")
        assert len(order["items"]) == 2
        assert "T" in order["order_date"]
        assert "T" in order["expected_delivery"]

    def test_restock_order_total_calculation(self, client):
        """Test that the order total is priced from forecast unit costs."""
        forecasts = {f["item_sku"]: f for f in client.get("/api/demand").json()}
        order = client.post("/api/restocking/orders", json={
            "items": [{"sku": "WDG-001", "quantity": 10}, {"sku": "GSK-203", "quantity": 20}],
            "budget": 1000
        }).json()

        expected = 10 * forecasts["WDG-001"]["unit_cost"] + 20 * forecasts["GSK-203"]["unit_cost"]
        assert abs(order["total_cost"] - expected) < 0.01
        assert abs(order["total_cost"] - sum(i["line_total"] for i in order["items"])) < 0.01

    def test_restock_order_lead_time_calculation(self, client):
        """Test that lead time is the slowest item and sets the expected delivery date."""
        from datetime import datetime

        forecasts = {f["item_sku"]: f for f in client.get("/api/demand").json()}
        order = client.post("/api/restocking/orders", json={
            "items": [{"sku": "WDG-001", "quantity": 1}, {"sku": "VLV-506", "quantity": 1}],
            "budget": 1000
        }).json()

        expected_lead = max(forecasts["WDG-001"]["lead_time_days"],
                            forecasts["VLV-506"]["lead_time_days"])
        assert order["lead_time_days"] == expected_lead

        ordered = datetime.fromisoformat(order["order_date"])
        delivery = datetime.fromisoformat(order["expected_delivery"])
        assert (delivery - ordered).days == expected_lead

    def test_submitted_order_appears_in_list(self, client):
        """Test that submitted orders are listed, newest first."""
        first = client.post("/api/restocking/orders", json={
            "items": [{"sku": "WDG-001", "quantity": 1}], "budget": 100
        }).json()
        second = client.post("/api/restocking/orders", json={
            "items": [{"sku": "FLT-405", "quantity": 1}], "budget": 100
        }).json()

        listed = client.get("/api/restocking/orders").json()

        assert [order["id"] for order in listed] == [second["id"], first["id"]]
        assert first["order_number"] != second["order_number"]

    def test_recommendations_can_be_submitted_as_order(self, client):
        """Test that a recommendation submitted unchanged is accepted at the same total."""
        recommendation = client.get("/api/restocking/recommendations?budget=4000").json()

        response = client.post("/api/restocking/orders", json={
            "items": [
                {"sku": item["sku"], "quantity": item["recommended_quantity"]}
                for item in recommendation["items"]
            ],
            "budget": 4000
        })

        assert response.status_code == 201
        assert abs(response.json()["total_cost"] - recommendation["total_cost"]) < 0.01

    def test_create_restock_order_over_budget(self, client):
        """Test that an order costing more than the budget is rejected and not stored."""
        response = client.post("/api/restocking/orders", json={
            "items": [{"sku": "WDG-001", "quantity": 100}], "budget": 10
        })
        assert response.status_code == 400
        assert "budget" in response.json()["detail"].lower()
        assert client.get("/api/restocking/orders").json() == []

    def test_create_restock_order_unknown_sku(self, client):
        """Test that an unknown SKU is a 404."""
        response = client.post("/api/restocking/orders", json={
            "items": [{"sku": "NOPE-999", "quantity": 1}], "budget": 1000
        })
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    def test_create_restock_order_invalid_payloads(self, client):
        """Test that empty orders and non-positive quantities fail validation."""
        invalid_payloads = [
            {"items": [], "budget": 100},
            {"items": [{"sku": "WDG-001", "quantity": 0}], "budget": 100},
            {"items": [{"sku": "WDG-001", "quantity": -5}], "budget": 100},
            {"items": [{"sku": "WDG-001", "quantity": 1}], "budget": -1},
            {"budget": 100},
        ]
        for payload in invalid_payloads:
            response = client.post("/api/restocking/orders", json=payload)
            assert response.status_code == 422, payload


class TestDemandForecastRestockFields:
    """Test suite for the restocking fields on demand forecasts."""

    def test_demand_forecasts_have_cost_and_lead_time(self, client):
        """Test that every forecast carries a positive unit cost and lead time."""
        data = client.get("/api/demand").json()
        assert len(data) > 0

        for forecast in data:
            assert isinstance(forecast["unit_cost"], (int, float))
            assert isinstance(forecast["lead_time_days"], int)
            assert forecast["unit_cost"] > 0
            assert forecast["lead_time_days"] > 0

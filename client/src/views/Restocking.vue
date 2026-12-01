<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error && !recommendations" class="error">{{ error }}</div>
    <div v-else>
      <div class="card budget-card">
        <div class="budget-row">
          <label class="budget-label" for="restock-budget">{{ t('restocking.budgetLabel') }}</label>
          <span class="budget-value">{{ formatMoney(budget) }}</span>
        </div>
        <input
          id="restock-budget"
          v-model.number="budget"
          class="budget-slider"
          type="range"
          min="0"
          :max="sliderMax"
          :step="BUDGET_STEP"
          @input="onBudgetInput"
        />
        <div class="budget-scale">
          <span>{{ formatMoney(0) }}</span>
          <span>{{ t('restocking.fullRestockCost', { amount: formatMoney(recommendations.full_restock_cost) }) }}</span>
          <span>{{ formatMoney(sliderMax) }}</span>
        </div>
      </div>

      <div v-if="error" class="error">{{ error }}</div>

      <div class="stats-grid">
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.budget') }}</div>
          <div class="stat-value">{{ formatMoney(recommendations.budget) }}</div>
        </div>
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.totalCost') }}</div>
          <div class="stat-value">{{ formatMoney(recommendations.total_cost) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.remainingBudget') }}</div>
          <div class="stat-value">{{ formatMoney(recommendations.remaining_budget) }}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.itemCount') }}</div>
          <div class="stat-value">{{ items.length }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.leadTime') }}</div>
          <div class="stat-value">{{ t('restocking.days', { count: recommendations.lead_time_days }) }}</div>
        </div>
      </div>

      <div v-if="placedOrder" class="confirmation">
        <div class="confirmation-title">
          {{ t('restocking.orderPlaced', { orderNumber: placedOrder.order_number }) }}
        </div>
        <div class="confirmation-detail">
          {{ t('restocking.orderDetail', {
            days: placedOrder.lead_time_days,
            date: formatDate(placedOrder.expected_delivery)
          }) }}
          <router-link to="/orders" class="confirmation-link">{{ t('restocking.viewOrders') }}</router-link>
        </div>
      </div>
      <div v-if="submitError" class="error">{{ submitError }}</div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.recommendedItems') }} ({{ items.length }})</h3>
          <button
            class="place-order-button"
            :disabled="submitting || items.length === 0 || !!placedOrder"
            @click="placeOrder"
          >
            {{ submitting ? t('restocking.placingOrder') : t('restocking.placeOrder') }}
          </button>
        </div>

        <div v-if="items.length === 0" class="empty-state">
          {{ t('restocking.empty') }}
        </div>
        <div v-else :class="['table-container', { refreshing }]">
          <table>
            <thead>
              <tr>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.itemName') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th class="col-number">{{ t('restocking.table.demandGap') }}</th>
                <th class="col-number">{{ t('restocking.table.recommendedQuantity') }}</th>
                <th class="col-number">{{ t('restocking.table.unitCost') }}</th>
                <th class="col-number">{{ t('restocking.table.lineTotal') }}</th>
                <th class="col-number">{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in items" :key="item.sku">
                <td><strong>{{ item.sku }}</strong></td>
                <td>{{ translateProductName(item.name) }}</td>
                <td>
                  <span :class="['badge', item.trend]">{{ t(`trends.${item.trend}`) }}</span>
                </td>
                <td class="col-number">{{ item.demand_gap.toLocaleString() }}</td>
                <td class="col-number">
                  <strong>{{ item.recommended_quantity.toLocaleString() }}</strong>
                  <span
                    v-if="item.isPartial"
                    class="badge warning partial-badge"
                    :title="t('restocking.partialHint', { quantity: item.recommended_quantity, gap: item.demand_gap })"
                  >
                    {{ t('restocking.partial') }}
                  </span>
                </td>
                <td class="col-number">{{ formatMoney(item.unit_cost, 2) }}</td>
                <td class="col-number"><strong>{{ formatMoney(item.line_total, 2) }}</strong></td>
                <td class="col-number">{{ t('restocking.days', { count: item.lead_time_days }) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrencyWithDecimals } from '../utils/currency'

const BUDGET_STEP = 100
const DEBOUNCE_MS = 150

export default {
  name: 'Restocking',
  setup() {
    const { t, currentLocale, currentCurrency, translateProductName } = useI18n()

    const loading = ref(true)
    const refreshing = ref(false)
    const error = ref(null)
    const budget = ref(0)
    const recommendations = ref(null)

    const submitting = ref(false)
    const submitError = ref(null)
    const placedOrder = ref(null)

    let debounceTimer = null
    // Number of the most recent recommendations request; see fetchRecommendations.
    let latestRequestId = 0

    const items = computed(() => {
      if (!recommendations.value) return []
      return recommendations.value.items.map(item => ({
        ...item,
        isPartial: item.recommended_quantity < item.demand_gap
      }))
    })

    // Round the slider's top end up to the next 1000 so the full restock cost
    // (not a multiple of the step) is always reachable.
    const sliderMax = computed(() => {
      const fullCost = recommendations.value ? recommendations.value.full_restock_cost : 0
      return Math.ceil(fullCost / 1000) * 1000
    })

    const fetchRecommendations = async (amount) => {
      // A slow response for an older budget must not overwrite a newer one, so
      // every request takes a number and only the latest one is applied.
      const requestId = ++latestRequestId
      try {
        refreshing.value = true
        const data = await api.getRestockRecommendations(amount)
        if (requestId !== latestRequestId) return
        recommendations.value = data
        error.value = null
      } catch (err) {
        if (requestId !== latestRequestId) return
        error.value = t('restocking.loadError') + ': ' + err.message
      } finally {
        if (requestId === latestRequestId) refreshing.value = false
      }
    }

    const loadInitial = async () => {
      loading.value = true
      // The slider range comes from full_restock_cost, which only the API
      // knows, so ask once with a zero budget before choosing a start value.
      await fetchRecommendations(0)
      if (recommendations.value) {
        // Start near half of the range, snapped to the slider step.
        budget.value = Math.round(sliderMax.value / 2 / BUDGET_STEP) * BUDGET_STEP
        await fetchRecommendations(budget.value)
      }
      loading.value = false
    }

    const onBudgetInput = () => {
      placedOrder.value = null
      submitError.value = null
      // Dragging fires an input event per step; wait until it settles.
      clearTimeout(debounceTimer)
      debounceTimer = setTimeout(() => fetchRecommendations(budget.value), DEBOUNCE_MS)
    }

    const placeOrder = async () => {
      // Once an order is placed the button stays off until the budget changes
      // (onBudgetInput clears placedOrder), so a second click cannot submit a duplicate.
      if (submitting.value || items.value.length === 0 || placedOrder.value) return
      try {
        submitting.value = true
        submitError.value = null
        placedOrder.value = await api.createRestockOrder({
          items: items.value.map(item => ({ sku: item.sku, quantity: item.recommended_quantity })),
          // Send the budget these items were computed for, not the slider
          // value, which may be ahead of the table while a fetch is pending.
          budget: recommendations.value.budget
        })
      } catch (err) {
        const detail = err.response && err.response.data && err.response.data.detail
        // FastAPI sends a string for 400/404 but a list of issues for 422.
        submitError.value = typeof detail === 'string'
          ? detail
          : t('restocking.submitError') + ': ' + err.message
      } finally {
        submitting.value = false
      }
    }

    const formatMoney = (amount, decimals = 0) => {
      return formatCurrencyWithDecimals(Number(amount) || 0, currentCurrency.value, decimals)
    }

    const formatDate = (dateString) => {
      const date = new Date(dateString)
      if (isNaN(date.getTime())) return '-'
      const locale = currentLocale.value === 'ja' ? 'ja-JP' : 'en-US'
      return date.toLocaleDateString(locale, { year: 'numeric', month: 'short', day: 'numeric' })
    }

    onMounted(loadInitial)
    onBeforeUnmount(() => clearTimeout(debounceTimer))

    return {
      t,
      BUDGET_STEP,
      loading,
      refreshing,
      error,
      budget,
      recommendations,
      items,
      sliderMax,
      submitting,
      submitError,
      placedOrder,
      onBudgetInput,
      placeOrder,
      formatMoney,
      formatDate,
      translateProductName
    }
  }
}
</script>

<style scoped>
.budget-row {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 0.75rem;
}

.budget-label {
  color: #64748b;
  font-size: 0.875rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.budget-value {
  font-size: 1.75rem;
  font-weight: 700;
  color: #0f172a;
  letter-spacing: -0.025em;
}

.budget-slider {
  width: 100%;
  accent-color: #2563eb;
  cursor: pointer;
}

.budget-scale {
  display: flex;
  justify-content: space-between;
  margin-top: 0.375rem;
  font-size: 0.813rem;
  color: #64748b;
}

.stats-grid {
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
}

.stat-value {
  font-size: 1.75rem;
}

.col-number {
  text-align: right;
}

.partial-badge {
  margin-left: 0.5rem;
  padding: 0.125rem 0.5rem;
}

/* Dim the table while a newer budget is being fetched */
.table-container.refreshing {
  opacity: 0.6;
  transition: opacity 0.15s ease;
}

.empty-state {
  text-align: center;
  padding: 2.5rem 1rem;
  color: #64748b;
  font-size: 0.938rem;
}

.place-order-button {
  padding: 0.5rem 1.25rem;
  border: none;
  border-radius: 6px;
  background: #2563eb;
  color: white;
  font-size: 0.875rem;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.2s ease;
}

.place-order-button:hover:not(:disabled) {
  background: #1d4ed8;
}

.place-order-button:disabled {
  background: #cbd5e1;
  cursor: not-allowed;
}

.confirmation {
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #065f46;
  padding: 1rem;
  border-radius: 8px;
  margin-bottom: 1.25rem;
  font-size: 0.938rem;
}

.confirmation-title {
  font-weight: 700;
  margin-bottom: 0.25rem;
}

.confirmation-link {
  margin-left: 0.5rem;
  color: #2563eb;
  font-weight: 600;
}
</style>

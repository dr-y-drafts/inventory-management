<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else>
      <!-- Budget slider -->
      <div class="card">
        <div class="budget-header">
          <label for="budget-slider" class="budget-label">{{ t('restocking.budget') }}</label>
          <span class="budget-value">{{ money(budget) }}</span>
        </div>
        <input
          id="budget-slider"
          v-model.number="budget"
          class="budget-slider"
          type="range"
          min="0"
          :max="maxBudget"
          :step="BUDGET_STEP"
          :disabled="submitting"
          :aria-valuetext="money(budget)"
        />
        <div class="budget-scale">
          <span>{{ money(0) }}</span>
          <span class="budget-hint">{{ t('restocking.budgetHint') }}</span>
          <span>{{ money(maxBudget) }}</span>
        </div>
      </div>

      <div class="stats-grid">
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.recommendedTotal') }}</div>
          <div class="stat-value">{{ money(recommendation.total_cost) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.remainingBudget') }}</div>
          <div class="stat-value">{{ money(recommendation.remaining_budget) }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.itemsToRestock') }}</div>
          <div class="stat-value">{{ recommendation.items.length }}</div>
        </div>
        <div class="stat-card danger">
          <div class="stat-label">{{ t('restocking.longestLeadTime') }}</div>
          <div class="stat-value">{{ t('restocking.leadTimeDays', { days: recommendation.max_lead_time_days }) }}</div>
        </div>
      </div>

      <!-- Feedback banners -->
      <div v-if="successOrder" class="alert success" role="status">
        {{ t('restocking.orderSuccess', {
          orderNumber: successOrder.order_number,
          date: formatDate(successOrder.expected_delivery)
        }) }}
        <router-link to="/orders">{{ t('restocking.viewInOrders') }}</router-link>
      </div>
      <div v-if="submitError" class="alert error" role="alert">{{ submitError }}</div>
      <div v-if="fetchError" class="alert error" role="alert">{{ fetchError }}</div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.title') }} ({{ recommendation.items.length }})</h3>
          <button
            type="button"
            class="place-order-button"
            :disabled="!canSubmit"
            @click="placeOrder"
          >
            {{ submitting ? t('restocking.placingOrder') : t('restocking.placeOrder') }}
          </button>
        </div>

        <div v-if="recommendation.items.length === 0" class="empty-state">
          {{ t('restocking.noItemsFit') }}
        </div>
        <div v-else :class="['table-container', { stale: isStale }]">
          <table>
            <thead>
              <tr>
                <th>{{ t('restocking.table.rank') }}</th>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.item') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th class="num">{{ t('restocking.table.growth') }}</th>
                <th class="num">{{ t('restocking.table.quantity') }}</th>
                <th class="num">{{ t('restocking.table.unitCost') }}</th>
                <th class="num">{{ t('restocking.table.lineTotal') }}</th>
                <th class="num">{{ t('restocking.table.leadTime') }}</th>
                <th>{{ t('restocking.table.supplier') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(item, idx) in recommendation.items" :key="item.sku">
                <td>{{ idx + 1 }}</td>
                <td><strong>{{ item.sku }}</strong></td>
                <td>{{ translateProductName(item.name) }}</td>
                <td>
                  <span :class="['badge', item.trend]">{{ t('trends.' + item.trend) }}</span>
                </td>
                <td class="num">{{ formatGrowth(item.growth_percent) }}</td>
                <td class="num">
                  <strong>{{ item.quantity.toLocaleString() }}</strong>
                  <span class="muted">{{ t('restocking.ofForecast', { forecast: item.forecasted_demand.toLocaleString() }) }}</span>
                  <span v-if="item.is_partial" class="badge warning partial-badge">{{ t('restocking.partial') }}</span>
                </td>
                <td class="num">{{ money(item.unit_cost, 2) }}</td>
                <td class="num"><strong>{{ money(item.line_total, 2) }}</strong></td>
                <td class="num">{{ t('restocking.leadTimeDays', { days: item.lead_time_days }) }}</td>
                <td>{{ item.supplier }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency'

const BUDGET_STEP = 500
const DEBOUNCE_MS = 250

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency, currentLocale, translateProductName } = useI18n()

    const loading = ref(true)
    const error = ref(null)
    const fetchError = ref(null)
    const submitError = ref(null)
    const successOrder = ref(null)
    const submitting = ref(false)

    // Slider value stays in USD; conversion happens only when formatting
    const budget = ref(0)
    const maxBudget = ref(0)
    const recommendation = ref({
      budget: 0,
      full_restock_cost: 0,
      total_cost: 0,
      remaining_budget: 0,
      max_lead_time_days: 0,
      items: []
    })

    // True from slider change until the matching response arrives
    const pending = ref(false)
    // True during initial setup so the budget watcher doesn't trigger a duplicate fetch
    let initializing = true
    let debounceTimer = null
    // Sequence counter: only the latest request may update state
    let requestSeq = 0

    const fetchRecommendations = async (value = budget.value) => {
      const seq = ++requestSeq
      pending.value = true
      try {
        const data = await api.getRestockRecommendations(value)
        if (seq !== requestSeq) return null // stale response, a newer request exists
        recommendation.value = data
        fetchError.value = null
        return data
      } catch (err) {
        if (seq !== requestSeq) return null
        console.error('Restock fetch error:', err)
        fetchError.value = t('restocking.loadFailed')
        throw err
      } finally {
        if (seq === requestSeq) pending.value = false
      }
    }

    const loadInitial = async () => {
      try {
        loading.value = true
        error.value = null
        // Budget 0 is a cheap call that tells us full_restock_cost (slider max)
        const probe = await fetchRecommendations(0)
        if (!probe) return
        maxBudget.value = Math.max(BUDGET_STEP, Math.ceil(probe.full_restock_cost / 1000) * 1000)
        // Default to ~50% of max, snapped to the slider step
        budget.value = Math.round(maxBudget.value / 2 / BUDGET_STEP) * BUDGET_STEP
        await fetchRecommendations(budget.value)
      } catch (err) {
        error.value = t('restocking.loadFailed')
      } finally {
        initializing = false
        loading.value = false
      }
    }

    watch(budget, () => {
      if (initializing) return
      successOrder.value = null
      submitError.value = null
      pending.value = true
      clearTimeout(debounceTimer)
      debounceTimer = setTimeout(() => {
        // Errors are surfaced via fetchError; slider stays usable
        fetchRecommendations().catch(() => {})
      }, DEBOUNCE_MS)
    })

    // Displayed recommendation does not match the slider (debounce or request in flight)
    const isStale = computed(() => pending.value || recommendation.value.budget !== budget.value)

    // The recommendation object that was last ordered successfully. Submit stays disabled
    // until a new recommendation arrives (slider moved), so the same order isn't placed twice.
    const submittedSnapshot = ref(null)

    const canSubmit = computed(() =>
      recommendation.value.items.length > 0 &&
      !submitting.value &&
      !isStale.value &&
      recommendation.value !== submittedSnapshot.value
    )

    const extractError = (err) => {
      const detail = err.response?.data?.detail
      if (Array.isArray(detail)) {
        const msgs = detail.map(d => d.msg).filter(Boolean).join('; ')
        if (msgs) return msgs
      } else if (typeof detail === 'string' && detail) {
        return detail
      }
      return t('restocking.submitFailed')
    }

    const placeOrder = async () => {
      if (submitting.value || !canSubmit.value) return
      // Submit the snapshot the user is looking at, not the live slider value
      const snapshot = recommendation.value
      const payload = {
        budget: snapshot.budget,
        items: snapshot.items.map(i => ({ sku: i.sku, quantity: i.quantity }))
      }
      submitting.value = true
      submitError.value = null
      successOrder.value = null
      try {
        successOrder.value = await api.createRestockOrder(payload)
        submittedSnapshot.value = snapshot
      } catch (err) {
        console.error('Restock order error:', err)
        submitError.value = extractError(err)
      } finally {
        submitting.value = false
      }
    }

    const money = (amount, decimals = 0) => {
      const value = Number(amount) || 0
      return decimals > 0
        ? formatCurrencyWithDecimals(value, currentCurrency.value, decimals)
        : formatCurrency(value, currentCurrency.value)
    }

    const formatGrowth = (pct) => {
      const n = Number(pct)
      if (isNaN(n)) return '-'
      return `${n > 0 ? '+' : ''}${n.toFixed(1)}%`
    }

    const formatDate = (dateString) => {
      const d = new Date(dateString)
      if (isNaN(d.getTime())) return '-'
      const locale = currentLocale.value === 'ja' ? 'ja-JP' : 'en-US'
      return d.toLocaleDateString(locale, { year: 'numeric', month: 'short', day: 'numeric' })
    }

    onMounted(loadInitial)

    onBeforeUnmount(() => {
      clearTimeout(debounceTimer)
      requestSeq++ // invalidate any in-flight response
    })

    return {
      t,
      BUDGET_STEP,
      loading,
      error,
      fetchError,
      submitError,
      successOrder,
      submitting,
      budget,
      maxBudget,
      recommendation,
      isStale,
      canSubmit,
      placeOrder,
      money,
      formatGrowth,
      formatDate,
      translateProductName
    }
  }
}
</script>

<style scoped>
.budget-header {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 0.75rem;
}

.budget-label {
  font-size: 0.875rem;
  font-weight: 600;
  color: #64748b;
}

.budget-value {
  font-size: 1.75rem;
  font-weight: 700;
  color: #0f172a;
}

.budget-slider {
  width: 100%;
  accent-color: #3b82f6;
}

.budget-scale {
  display: flex;
  justify-content: space-between;
  margin-top: 0.25rem;
  font-size: 0.813rem;
  color: #64748b;
}

.alert {
  padding: 0.75rem 1rem;
  border-radius: 8px;
  margin-bottom: 1.25rem;
  font-size: 0.875rem;
  border: 1px solid;
}

.alert.success {
  background: #f0fdf4;
  border-color: #bbf7d0;
  color: #166534;
}

.alert.error {
  background: #fef2f2;
  border-color: #fecaca;
  color: #991b1b;
}

.alert a {
  margin-left: 0.5rem;
  font-weight: 600;
  color: inherit;
  text-decoration: underline;
}

.place-order-button {
  padding: 0.5rem 1rem;
  border: none;
  border-radius: 6px;
  font-size: 0.813rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.2s ease;
  white-space: nowrap;
  background: #3b82f6;
  color: white;
}

.place-order-button:hover:not(:disabled) {
  background: #2563eb;
}

.place-order-button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* Dim the table while the slider value and the displayed rows are out of sync */
.table-container.stale {
  opacity: 0.6;
  transition: opacity 0.2s;
}

.num {
  text-align: right;
}

.muted {
  margin-left: 0.375rem;
  font-size: 0.75rem;
  color: #64748b;
}

.partial-badge {
  margin-left: 0.375rem;
}

.empty-state {
  padding: 1.5rem;
  text-align: center;
  color: #64748b;
}
</style>

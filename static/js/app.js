document.addEventListener("DOMContentLoaded", () => {
  // Bootstrap toasts
  if (window.bootstrap) {
    document.querySelectorAll(".toast").forEach(t => new bootstrap.Toast(t).show());
  }

  // Chart (Dashboard)
  const el = document.getElementById("kpiChart");
  if (el && window.Chart && window.__CHART_POINTS__) {
    const labels = window.__CHART_POINTS__.map(p => p.label);
    const income = window.__CHART_POINTS__.map(p => p.income);
    const expense = window.__CHART_POINTS__.map(p => p.expense);

    new Chart(el, {
      type: "line",
      data: {
        labels,
        datasets: [
          { label: "Income", data: income, tension: 0.35 },
          { label: "Expense", data: expense, tension: 0.35 }
        ],
      },
      options: {
        responsive: true,
        plugins: {
          legend: { position: "bottom" },
          tooltip: { mode: "index", intersect: false }
        },
        interaction: { mode: "nearest", axis: "x", intersect: false },
        scales: {
          y: { beginAtZero: true }
        }
      }
    });
  }
});

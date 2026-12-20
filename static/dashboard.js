const filters = document.querySelector(".filter-panel");
const query = new URLSearchParams(location.search);
if (window.matchMedia("(max-width: 840px)").matches) {
  filters.open = Boolean(query.get("seller") ||
    query.get("severity") ||
    query.get("status"));
}

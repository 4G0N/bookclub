// Move focus to an error summary or warning so screen readers and keyboard users land on it.
(function () {
  var el = document.getElementById('error-summary') || document.getElementById('repeat-warning');
  if (el) el.focus();
})();

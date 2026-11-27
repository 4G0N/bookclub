// Ask for confirmation before submitting destructive forms.
document.addEventListener('submit', function (e) {
  var f = e.target.closest('form.confirm-form');
  if (f && !window.confirm(f.dataset.confirm || 'Are you sure?')) e.preventDefault();
});

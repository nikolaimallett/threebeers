// rating_slider.js — the check-in form's rating slider (flows.md: check-in).
// The number field is the field that posts: empty means no rating, and it is
// the whole story with JS disabled. The slider is an enhancement — it ships
// hidden and appears only once this script runs, because a slider that cannot
// fill the field would be a dead control. It fills the field, and the field
// moves the slider; the field stays authoritative.
(function () {
  const number = document.getElementById("rating-input");
  const slider = document.getElementById("rating-slider");
  if (!number || !slider) {
    return;
  }
  slider.hidden = false;
  slider.addEventListener("input", function () {
    number.value = slider.value;
  });
  number.addEventListener("input", function () {
    slider.value = number.value;
  });
})();
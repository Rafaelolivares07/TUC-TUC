(() => {
  const carousel = document.querySelector('.market-carousel');
  if (!carousel) return;
  const slides = [...carousel.querySelectorAll('img')];
  if (slides.length < 2) return;
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  let current = 0;
  window.setInterval(() => {
    if (document.hidden || carousel.matches(':hover')) return;
    slides[current].hidden = true;
    current = (current + 1) % slides.length;
    slides[current].hidden = false;
  }, 7000);
})();

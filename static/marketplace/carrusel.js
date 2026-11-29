(() => {
  const carousel = document.querySelector('.market-carousel');
  if (!carousel) return;
  const slides = [...carousel.querySelectorAll('img')];
  if (slides.length < 2) return;
  const descripcion = document.getElementById('hero-descripcion');
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  let current = 0;
  window.setInterval(() => {
    if (document.hidden || carousel.matches(':hover')) return;
    slides[current].hidden = true;
    current = (current + 1) % slides.length;
    const slide = slides[current];
    slide.hidden = false;
    if (descripcion) descripcion.textContent = slide.dataset.descripcion;
  }, 7000);
})();

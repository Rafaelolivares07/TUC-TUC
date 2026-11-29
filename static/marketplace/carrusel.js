(() => {
  const carousel = document.querySelector('.market-carousel');
  if (!carousel) return;
  const slides = [...carousel.querySelectorAll('img')];
  if (slides.length < 2) return;
  const frase = document.getElementById('hero-frase');
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  let current = 0;
  window.setInterval(() => {
    if (document.hidden || carousel.matches(':hover')) return;
    slides[current].hidden = true;
    current = (current + 1) % slides.length;
    const slide = slides[current];
    slide.hidden = false;
    if (frase && slide.dataset.descripcion) {
      frase.textContent = slide.dataset.descripcion;
      frase.classList.remove('cambia');
      void frase.offsetWidth;
      frase.classList.add('cambia');
    }
  }, 7000);
})();

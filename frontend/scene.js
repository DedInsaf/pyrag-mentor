// The photo is the fixed background. Only weather layers and a marked tree move.
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

export function createScene(stage, image, canvas) {
  const ctx = canvas.getContext("2d");
  const photoLayer = document.createElement("canvas");
  const photoCtx = photoLayer.getContext("2d");
  let frame = null;
  let motion = true;
  let visible = true;
  let raf = 0;
  let foliage = null;
  let particles = [];
  let width = 0;
  let height = 0;
  let filter = "none";
  let storm = false;
  let fog = 0;
  let drift = 0;
  let wind = 0;

  function cachePhoto() {
    if (!foliage || !frame || !image.complete || !image.naturalWidth || !width) return;
    photoLayer.width = width;
    photoLayer.height = height;
    photoCtx.filter = filter;
    photoCtx.drawImage(image, 0, 0, width, height);
  }

  function layout() {
    const bounds = image.getBoundingClientRect();
    if (!bounds.width || !bounds.height) return;
    const density = Math.min(2, window.devicePixelRatio || 1);
    width = canvas.width = Math.round(bounds.width * density);
    height = canvas.height = Math.round(bounds.height * density);
    cachePhoto();
    update();
  }

  function swayTree(time) {
    if (!foliage || !motion || wind < 3 || !photoLayer.width) return;
    const x = foliage.x * width;
    const y = foliage.y * height;
    const radius = Math.min(width, height) * 0.17;
    const amplitude = clamp(wind / 50, 0.08, 1) * radius * 0.14;
    ctx.save();
    ctx.beginPath();
    ctx.ellipse(x, y, radius, radius, 0, 0, 2 * Math.PI);
    ctx.clip();
    const left = Math.max(0, Math.floor(x - radius));
    const right = Math.min(width, Math.ceil(x + radius));
    const top = Math.max(0, Math.floor(y - radius));
    const bottom = Math.min(height, Math.ceil(y + radius));
    const step = Math.max(2, Math.round(radius / 25));
    for (let row = top; row < bottom; row += step) {
      const strip = Math.min(step, bottom - row);
      const strength = Math.max(0, 1 - (row - top) / (2 * radius));
      const offset = Math.sin(time * (2 + wind / 28) + row / radius) * amplitude * strength;
      ctx.drawImage(photoLayer, left, row, right - left, strip, left + offset, row, right - left, strip);
    }
    ctx.restore();
  }

  function paint(milliseconds = 0) {
    const time = milliseconds / 1000;
    ctx.clearRect(0, 0, width, height);
    swayTree(time);
    if (fog) {
      const gradient = ctx.createLinearGradient(0, 0, 0, height);
      gradient.addColorStop(0, "rgba(209, 224, 237," + fog + ")");
      gradient.addColorStop(0.68, "rgba(217, 229, 238," + fog * 0.77 + ")");
      gradient.addColorStop(1, "rgba(207, 219, 232," + fog * 0.32 + ")");
      ctx.fillStyle = gradient;
      ctx.fillRect(0, 0, width, height);
    }
    if (storm && motion && Math.sin(time * 0.79) > 0.998) {
      ctx.fillStyle = "rgba(199, 220, 255, 0.12)";
      ctx.fillRect(0, 0, width, height);
    }
    const scale = Math.max(0.65, width / 680);
    for (const particle of particles) {
      const { x, y, speed, size, type } = particle;
      const shift = type === "snow" ? Math.sin(time * 2 + y * 12) * 0.018 : 0;
      const px = ((x + time * drift * speed + shift) % 1 + 1) % 1 * width;
      const py = ((y + time * (type === "air" ? 0 : speed)) % 1) * height;
      ctx.beginPath();
      if (type === "snow") {
        ctx.fillStyle = "rgba(255, 255, 255, 0.83)";
        ctx.shadowColor = "#3a5b7a";
        ctx.shadowBlur = 1.5 * scale;
        ctx.arc(px, py, size * scale, 0, Math.PI * 2);
        ctx.fill();
        ctx.shadowBlur = 0;
      } else {
        ctx.lineWidth = (type === "rain" ? 1.4 : 0.9) * scale;
        ctx.strokeStyle = type === "rain" ? "rgba(211, 236, 255, 0.68)" : "rgba(231, 245, 255, 0.32)";
        ctx.moveTo(px, py);
        const length = size * scale;
        ctx.lineTo(px + (type === "air" ? Math.sign(drift || 1) : drift) * length, py + (type === "air" ? 2 : length));
        ctx.stroke();
      }
    }
  }

  function animate(time) {
    raf = 0;
    paint(time);
    raf = requestAnimationFrame(animate);
  }

  function update() {
    cancelAnimationFrame(raf);
    raf = 0;
    canvas.hidden = !frame;
    image.style.filter = frame ? filter : "none";
    if (!frame || !width) return;
    if (motion && visible && (particles.length || storm || foliage && wind >= 3)) {
      raf = requestAnimationFrame(animate);
    } else {
      paint();
    }
  }

  new ResizeObserver(layout).observe(stage);
  image.addEventListener("load", layout);
  return {
    show(next) {
      frame = next;
      if (frame) {
        const weather = frame.forecast;
        const { rain_mm: rain, snow_cm: snow } = frame.scene;
        fog = frame.scene.fog;
        wind = Math.max(weather.wind_speed_10m ?? 0, (weather.wind_gusts_10m ?? 0) * 0.72);
        storm = weather.weather_code >= 95;
        const direction = weather.wind_direction_10m;
        const across = direction == null ? 0.55 : -Math.sin(direction * Math.PI / 180);
        drift = clamp(across * wind / 22, -1.3, 1.3);
        if (Math.abs(drift) < 0.12 && wind >= 14) drift = 0.12;
        const daylight = weather.is_day ? 1 : 0.67;
        const clouds = weather.cloud_cover / 100;
        filter = `brightness(${daylight * (1 - clouds * 0.13)}) saturate(${1 - clouds * 0.24})`;
        particles = [];
        const add = (type, count, speed, size) => {
          for (let i = 0; i < count; i++) {
            particles.push({ type, x: Math.random(), y: Math.random(),
              speed: speed * (0.65 + Math.random() * 0.65), size: size * (0.5 + Math.random()) });
          }
        };
        if (rain > 0) add("rain", Math.round(clamp(24 + rain * 30, 24, 330)), 0.8, 20 + Math.min(12, rain * 2));
        if (snow > 0) add("snow", Math.round(clamp(16 + snow * 76, 16, 230)), 0.15, 2.5);
        if (!rain && !snow && wind >= 14) add("air", Math.round(clamp(wind / 2, 7, 30)), 0.8, 32);
      }
      cachePhoto();
      update();
    },
    setMotion(value) { motion = value; update(); },
    setVisible(value) { visible = value; update(); },
    setFoliage(point) {
      foliage = point;
      if (!foliage) photoLayer.width = 0;
      cachePhoto();
      update();
    },
  };
}

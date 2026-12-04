/* Landing page: search intent is handed to the board as a guest session. */

const $ = (id) => document.getElementById(id);

$("footYear").textContent = String(new Date().getFullYear());

function goToBoard(role, place) {
  const params = new URLSearchParams({ guest: "1" });
  if (role.trim()) params.set("role", role.trim());
  if (place.trim()) params.set("location", place.trim());
  location.assign(`/app?${params.toString()}`);
}

$("homeSearch").addEventListener("submit", (event) => {
  event.preventDefault();
  goToBoard($("homeRole").value, $("homeLocation").value);
});

document.querySelectorAll("#homePresets button").forEach((preset) => {
  preset.addEventListener("click", () => {
    $("homeRole").value = preset.dataset.q;
    $("homeRole").focus();
  });
});

/* Subtle pointer tilt on the 3D scene. */
const stage = document.querySelector(".home-stage");
if (stage && !window.matchMedia("(pointer: coarse)").matches) {
  stage.addEventListener("pointermove", (event) => {
    const rect = stage.getBoundingClientRect();
    const px = (event.clientX - rect.left) / rect.width - 0.5;
    const py = (event.clientY - rect.top) / rect.height - 0.5;
    stage.style.transform = `perspective(1200px) rotateY(${(px * 7).toFixed(2)}deg) rotateX(${(-py * 5).toFixed(2)}deg)`;
  });
  stage.addEventListener("pointerleave", () => {
    stage.style.transform = "";
  });
}

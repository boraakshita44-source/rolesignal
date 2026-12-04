/* Sign in / create account. Mode follows the URL: /signin or /signup. */

const $ = (id) => document.getElementById(id);
const signup = location.pathname.startsWith("/signup");

const copy = signup
  ? {
      title: "Create your account",
      sub: "One upload, then a ranked shortlist of jobs you actually qualify for.",
      submit: "Create account",
      password: "new-password",
      hint: "10+ characters",
      foot: `Already have an account? <a href="/signin">Sign in</a>`,
    }
  : {
      title: "Welcome back",
      sub: "Sign in to load your matches, saved jobs and roadmap.",
      submit: "Sign in",
      password: "current-password",
      hint: "10+ characters",
      foot: `New here? <a href="/signup">Create a free account</a>`,
    };

document.title = `${signup ? "Create account" : "Sign in"} — RoleSignal`;
$("authTitle").textContent = copy.title;
$("authSub").textContent = copy.sub;
$("submitLabel").textContent = copy.submit;
$("password").setAttribute("autocomplete", copy.password);
$("hintLabel").textContent = copy.hint;
$("authFoot").innerHTML = copy.foot;
$("nameField").hidden = !signup;
$("name").required = signup;
$("toSignin").classList.toggle("active", !signup);
$("toSignup").classList.toggle("active", signup);

/* ------------------------------------------------------------ interactions */

$("pwToggle").addEventListener("click", () => {
  const input = $("password");
  const showing = input.type === "text";
  input.type = showing ? "password" : "text";
  $("pwToggle").textContent = showing ? "Show" : "Hide";
  $("pwToggle").setAttribute("aria-label", showing ? "Show password" : "Hide password");
});

function showError(message) {
  const box = $("authError");
  box.textContent = message;
  box.hidden = !message;
}

function markInvalid(input, invalid) {
  input.classList.toggle("invalid", invalid);
}

["email", "password", "name"].forEach((id) => {
  $(id).addEventListener("input", () => {
    markInvalid($(id), false);
    showError("");
  });
});

/* ------------------------------------------------------------------ submit */

$("authForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  showError("");

  const email = $("email").value.trim();
  const password = $("password").value;
  const name = $("name").value.trim();

  let problem = "";
  if (signup && name.length < 2) problem = "Tell us your name so the dashboard can greet you.";
  else if (!/^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/.test(email)) problem = "Enter a valid email address.";
  else if (signup && password.length < 10) problem = "Use at least 10 characters for the password.";
  else if (!password) problem = "Enter your password.";

  if (problem) {
    showError(problem);
    markInvalid($(signup && name.length < 2 ? "name" : "email"), /email|name so/i.test(problem));
    markInvalid($("password"), /password/i.test(problem));
    return;
  }

  const button = $("submitBtn");
  button.disabled = true;
  const label = $("submitLabel").textContent;
  $("submitLabel").innerHTML = `<span class="spinner"></span>${signup ? "Creating account" : "Signing in"}`;

  try {
    const response = await fetch(`/api/auth/${signup ? "signup" : "signin"}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, email, password }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "That did not work. Try again.");
    sessionStorage.removeItem("rolesignal_guest");
    location.href = "/app";
  } catch (err) {
    showError(err.message);
    button.disabled = false;
    $("submitLabel").textContent = label;
  }
});

/* ------------------------------------------------------------------- 3D UI */

function attachTilt(el, max) {
  if (!el || window.matchMedia("(pointer: coarse)").matches) return;
  el.addEventListener("pointermove", (event) => {
    const rect = el.getBoundingClientRect();
    const px = (event.clientX - rect.left) / rect.width - 0.5;
    const py = (event.clientY - rect.top) / rect.height - 0.5;
    el.style.transform = `perspective(1400px) rotateY(${(px * max).toFixed(2)}deg) rotateX(${(-py * max).toFixed(2)}deg)`;
  });
  el.addEventListener("pointerleave", () => {
    el.style.transform = "";
  });
}

attachTilt(document.querySelector(".auth-visual"), 2.4);
attachTilt(document.querySelector(".auth-card"), 3.2);

$("email").focus();

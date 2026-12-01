const widget = document.getElementById("chat-widget");
const toggle = document.getElementById("chat-toggle");
const form = document.getElementById("chat-form");
const input = document.getElementById("chat-input");
const messages = document.getElementById("chat-messages");

toggle.addEventListener("click", () => {
  widget.classList.toggle("closed");
});

const RESPONSES = [
  { keys: ["park", "parking", "car"], reply: "Yes, we have free on-site parking for all hotel guests." },
  { keys: ["breakfast", "food", "eat"], reply: "Breakfast is included with every room, served 7:30–10:00am in our restaurant." },
  { keys: ["pet", "dog", "cat"], reply: "We welcome well-behaved dogs in selected rooms for £15 per night — just let us know when booking." },
  { keys: ["cancel", "refund"], reply: "Flexible bookings can be cancelled free of charge up to 48 hours before arrival." },
  { keys: ["price", "cost", "rate", "night"], reply: "Rooms start at £110 per night for the Courtyard Double. What dates are you looking at, and how many guests?" },
  { keys: ["check-in", "checkin", "check in", "arrival"], reply: "Check-in is from 3pm and check-out is by 11am. Early check-in may be available on request." },
  { keys: ["book", "availability", "room"], reply: "I can help with that — what dates are you looking at, and how many guests?" },
];

function botReply(text) {
  const lower = text.toLowerCase();
  const match = RESPONSES.find(r => r.keys.some(k => lower.includes(k)));
  return match ? match.reply : "Thanks for your message! One of our team will follow up shortly — or you can call us on +44 20 7946 0958.";
}

function addMessage(text, sender) {
  const div = document.createElement("div");
  div.className = "msg " + sender;
  div.textContent = text;
  messages.appendChild(div);
  messages.scrollTop = messages.scrollHeight;
}

form.addEventListener("submit", (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  addMessage(text, "user");
  input.value = "";
  setTimeout(() => addMessage(botReply(text), "bot"), 500);
});

if (new URLSearchParams(window.location.search).get("seed") === "1") {
  const script = [
    ["user", "Do you have parking?"],
    ["bot", botReply("parking")],
    ["user", "Is breakfast included?"],
    ["bot", botReply("breakfast")],
  ];
  script.forEach(([sender, text], i) => {
    setTimeout(() => addMessage(text, sender), 300 * (i + 1));
  });
}

import { render } from "preact";

import { App } from "./App";
import "react-json-view-lite/dist/index.css";
import "./style.css";

const root = document.getElementById("app");
if (root) {
  render(<App />, root);
} else {
  // index.html lost its mount point: a silent empty page reads as a crash, so
  // say what is actually wrong instead
  document.body.textContent = "socials: #app mount point is missing from index.html";
}
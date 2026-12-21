import { render } from "preact";

import { App } from "./App";
import "react-json-view-lite/dist/index.css";
import "./style.css";

const root = document.getElementById("app");
if (root) render(<App />, root);
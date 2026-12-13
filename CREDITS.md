# Credits

This project is a fleet-shaped take on ideas from two projects. No code from either is included; the ideas are
reimplemented and adapted, and both are credited here with thanks.

## karpathy/autoresearch

https://github.com/karpathy/autoresearch, by Andrej Karpathy, MIT licence.

The core loop: give an agent a real setup and one metric, let it modify the code, run a fixed evaluation, keep the
change if the metric improved and reset it if not, and log every experiment to a tab-separated results file. Also the
simplicity criterion (at equal metric, simpler is better) and the idea that the human programs the research
organisation in Markdown rather than editing the code.

## uditgoenka/autoresearch

https://github.com/uditgoenka/autoresearch, by Udit Goenka, MIT licence.

A Claude Code skill that generalised the loop: a verify command and a guard command, an orchestrator with "units
remaining" and plateau detection, a research loop with saturation and confidence by number of sources, and
independent verification on a held-out set so a change can't game its own metric.

## What is new here

Running the method as a scheduled fleet of separate headless agents with their own permissions; a plain-Python state
machine between them; a reviewer on another model family; human-only gates; the subscription-token brakes; and the
lessons from a production fleet.

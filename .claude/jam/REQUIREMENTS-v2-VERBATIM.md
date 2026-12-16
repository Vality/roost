# Roost — verbatim requirements, round 2 (v0.2)

Captured 2026-12-16 from the owner's message. Nothing paraphrased.

## Owner's message (verbatim)

> A few new requirements to add to the foray.
> - We should add an ability with multiple user connections for user permissions and identity. Either connecting acp clients pass in a key or identifier somehow, or theres a command that takes a password securely without storing it anywhere and untill then the connection is read only.
> - Regarding multiple models, given I want this harness to be home inferrence friendly, it would be good to have various methods to rotate between different models the cards cant load at once, eg, divide the agents into sets, only the models in a set are loaded at once, only one set is loaded at once and only the agents in that set are active at once, inputs for other agents get queued, analagous to different shifts, or different birds active at different times of day (though a shift length can be any time, much less than a day. Alternately the active shift can periodically vote on which shift should go next, with a limit being only able to elect itself once, or can trigger a vote on command with a tool use at a critical mass. Alternately with a performance hit, an election of every agent is made on its own model, once over a longer span (several hours or a day) where all agents of all models vote without communication on which shift should go next, with sqeuential model loading
> - There should be tools for setting up a team of agents , interactively with a specially made one off agent designed to interview and help build and validate a config. Or the user can drop in files manually.
> - The classifier used to guard against misbehavior shall also check the agents attempts, and in occasional cases add extra info to the agents next prompt with information on a tool the agent would otherwise have to discover.
> - The agents have an ability to borrow ssh keys (which normally dont live in their account, so they can run commands on a remote device the user uses, this is done through a special tool, which they also give the commands to with a timeout and asyncv delivery. This asks a user approval and if they do (or give approval for a time period, the agent can run commands on that box.
> - Actually that gives me an idea, they could identify the user by the linux / unix user commecting to the acp server (which runs in the agents account, so we use the os security.
> - The agents should as a stretch goal have the opertunity to once a day or week (configurable freely) post a blog post, which gets exported to a configurable static generation tool, if they havnt done so they are prompted during one of their runs after a certain time. It is not mandatory but encouraged. Then can be integrated into various hosting or blogs. The user will approve any entries and can annotate them before they are published however.
> - If shifts are enabled agents know how long till the next shift.
> With that said go ahead and begin project development till I say otherwise. I will be around but working on other things so treat it as afk mode and work continuously as we discussed before to the standards we set berfore for completion, its fine if it takes very long

## Constraints in force

- AFK mode: decide + log to `.claude/questions_for_user.md`; do not block on questions.
- Continue until the owner says stop.
- Same standards as round 1: automated tests, live tests against DeepSeek-Flash via LiteLLM,
  docs as we go, commit/push to the private repo, credit properly, no more than 3 agents at once
  (none used so far), M4 only for senior-engineer-grade questions.

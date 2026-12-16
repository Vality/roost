# Roost — verbatim requirements capture

**Purpose:** durable, verbatim capture of the owner's requirements, taken from the
opening brief before conversation history could be compressed. Nothing in this file
is paraphrased. Paraphrase and design decisions live in `BRD.md` / `design/`.

Captured: 2026-12-16 (session start). Source: owner's opening message to the
coordinator, plus the owner's answers to the three clarifying questions and one
mid-turn correction.

---

## 1. Owner's opening brief (verbatim)

> Hey, id like to try something interesting, either as a stand alone app or as a addon to an existing llm harness like the deepseek one (which I hear is plugin based), or even as an addon or fork of another harness.
>
> I would like to create a model harness (which should also be acp compatible, and ideally multi-modal, where the user is connected to a community of persistent agents, with a set of unique roles and prompts, and their own thinking level, and the user can configue if they all use the same model or pick one for each. It will back onto an openapi or anthropic like endpoint, and will respect skills and other common conventions of those ecosystems where reasonable.
>
> Rather than acting only when prompted, each uniquely roled agent is asyncronously nudged to undertake autonamous activities, on a timer definable in config, or as quickly as possible without throttling. They can be paused either individually or all with a chat command, and other common chat commands should be possible, where reasonably adaptable to the chat room multi agent format
>
> There can be a base CLI mode for testing, but expect it to be primarily used as an API or server for clients like paseo which plug into a harness, also consider a paseo extension.
>
> Ideally if it can be made so the user can see all the agents in the room, and a little info about each of them and their "health" and a summary of what they are doing.
>
> My default messages the user sends get added to the chat feed. This feed is part of what is fed to all of the models at the prompt of each trigger. However the user can @ message a specific agent to have them triggered immediately regardless of their activation status. The agents should be able to use tools, multi modality / omni if supported, etc.
>
> Feel free to base code on existing harnesses if they have permissive OSS lisences (eg opencode) to not replecate all the basic functions if you dont need to.
>
> The agents will have tools they are reminded of in each prompt to message each other based on ongoing objectices and conversation history (which rolls off based on max context but agents can request a summary of the last N hours logs, where n maybe 1 hour, 1 day, or 7 days, or they can make an ad hoc request for older events from a log, but those will not be pregenerated so will be slower.
>
> Like a chat room the history is saved a long time. Its cheap text logs, we can rotate them out at a decent size, maybe a few GIB, but make it configurable.
>
> Otherwise make the design feature rich, reuse where you can unencumbered by licensing, though credit properly where you do so, liberally research online, and choose stacks and techs sensibly. And make a private github repo ro store it for now. Also feel free to dispatch Minimax M4 agents **sparingly** for complex reasoning design or tasks, but do so carefully as they are highly expensive. Treat this as a jam, but aim to get a polished, finished usable product.
>
> Write rich automated tests, but also test by using it yourself with agents plugged into Deepseek 4.1 flash, through this litellm on this box, for actual effectiveness, responsiveness to commands, and how it develops.
>
> The user can set a mission or topic which is periodically reminded to the agents, but they are not forced to persue it directly or immediately.
>
> Each agent in addition to having access to configurable mcp servers (which can be dynamically discovered, through progressive discoverey, there the agent is initially told roughly what each mcp is for, with a summary of capabilities, it can enquire more and get a list or sublist of the tools, and then dig into specific tool descriptions, to minimise private context. The agent is told what other agents are in the room, and what humans are there, and those humans (user)names. They see the chat log and have the trools I mentioned to get summaries. They can send messages to the whole channel which appear on the general channel, or they can also @ another agent which triggers them immediately with a special primpt. They can also use a cli effectively, and those commands can be router to a sandbox, hermes style, either their own user accounts, a joint user account, a container, or a set of containers they can each access, what would be even better would be if they could have their own user account (collectively) on an isolated "virtual" desktop where they could run apps and do basic computer use, perhaps as their own user on the host machine, or alternately in a container or VM, at the users option, lets stick with that last one. Its important they have some kind of web search and / or web access, but not sure the best way to do that if via mcp, or via a built in tool. Up to you.
>
> Each agent will have a limited area to store personal memories and notes, and the group will have a much larger area to store memories, ideally as some kind of local stored embedding / association form. However things age out gradually if not accessed often
>
> On second thought, with each activation the agent is also given a short summary of the last hour, day, week, month, and if applicable year. And has tools to ask more about a period or ask questions to a search.
>
> It is targeted at being run as a backend server with a systemd service, compatible with multiple front ends including paseo via an addon or acp or both.
>
> Every time an agent is run, it runs fore some chosen amount of time, recieving a warning when that time is running out, it has some ability to leave background things running while it sleeps, the user can also switch between giving the agents alternating turns as quickly as possible, and each having a time block (to optimize KV cache if they cant store all of them at once locally), or even be configured to run concurrently.
>
> as a stretch goal, allow multiple users to connect to the harness at once through a client server protocol (through ssh etc) or multiple acp clients connected to a single server. Potentially even allow integration with a chat client if there is one with a protocol which makes it easy to quickly register a bunch of bot accounts, would be fun to see the bots in a literal chatroom, and able to interact with members in there.
>
> CLI usages and writing tool calls go through a classifier prompt where an independent model classifies if the command is destructive as well as a prompt on the recent events and context.
>
> The idea / vision is to have a persistent team of agents who can be directed with tasks for the user(s), but also acts like a real dev team, with their own interests, side ideas, and perspectives and opinions and skills, and potentially even models or thinking levels and prompts. The agents are encourages to message each other, pick their own objectives within the realm of the project, inspect and praise or criticise each other or even the user, record notes and improvements to the team. The user can have as much or as little input as they want, the agents if left alone will continue the objective sensibly, but never perform a destructive action or remove the stated objective, or settle for objectively worse than specified without discussion with the user and agreement.
>
> where possible the prompts should be optimized for prefix caching where more static data is at the start. The amount of chat history given and detail on tools etc, is dynamically optimized to achieve a prompt length on each call which is no more than a value set by the user, by default a sensible % of context size, context size is also configurable, and the agents local context is kept in a second short part of the prompt, with tiered dynamic compression, to allow increasingly vague memories of more distant events, with buckets of various compression levels older memories demote to, eventually aging out after blurring a great deal over time.
>
> Optionally agents and humans can post to multiple channels, and channels can furthermore optionally be associated with a working directory agent commands happen in, this allows agents to work on multiple different projects at once without stepping on each others toes. Skills can be given to either a specific agent or all of them and are progressively discovered similarly to mcps. For skills, agent definitions etc, lets reuse common industry file conventions for storing this..
>
> Document as we go, both in terms of user docs and technical docs.
>
> Beyond that, I think you understand the vision, use good judgement, or reach out to minimax m4 for hard brainstorming, to understand how to enhance beyond what I directly specified, and clearly document these designs.
>
> Now I would like you to work on this project autonamously, I will check in on your progress now and then but I will let you make decisions and how to run things within the parameters, based on understanding and extending the vision.
>
> Please continue work untill I give an explicit stop, or the project is fully featured, tested both manually and automaticallty, with you actually using the app on the api for tests and inspecting logs and what happens, including all features described, with a wide range of QOL and EOL features similar to the rest of the market, which ytou and agents can do research on. Dispatch no more than 3 agents at once, do not assume an agent is back till you get a response. Also ensure the concept is actually working well and the agents aernt degenerating into ineffective loops etc and that they work with a vcariety of objectives while still having their own preferences and styles, and can be given goals as the objective either very open or very closed ended, anything from, make something or play a game you find interestring, to debug this specific issue with me. Each agent can have configurable capabilities and permissions with all these features in the config.
>
> Before you begin, any questions?

## 2. Owner's answers to clarifying questions

Asked: project name; implementation stack; MiniMax-M4 budget.

> **Name:** "I like Roost! Though do check it isnt already in use for anything similar, lets also go with a bird theme throughout."

> **Stack:** "Which language do you know best as deepseek 4.1 flash? Check your scores if you need to, use the stack you are most familiar with, this isnt a super CPU bound project if I understand correctly. But a system of libraries will be nice."

> **M4 budget:** "You dont have a set cap, but before using it each time, ask the question "Is this something I would go to a senior engineer for if I were an intermediate engineer for help" to decide if to do so."

Name check performed (gh search, PyPI, npm, web): no existing agent-harness project called Roost.
npm has an unrelated `roost` provisioning toolkit (not a conflict for a private repo).
PyPI `roost` does not exist. `roost.ai` exists — an enterprise QA/testing commercial
product ("RoostGPT"), unrelated in domain. Kept the name; noted as a trademark caveat.

## 3. Mid-turn correction (verbatim)

> There is a roost here, but I feel like it has very little in common to what we are doing:
> https://roost.ai/
>
> "
> I-native quality engineering platform
> AI-Native Quality Engineering for Enterprise Software Teams
>
> RoostGPT transforms requirements, code, APIs, UI flows, and enterprise context into maintained test assets, auditable coverage, and release-readiness intelligence — helping engineering teams reduce QA bottlenecks, improve coverage, and lower delivery risk across the SDLC.
> "
>
> Also please make sure to record down all the requirements asap before history potentially gets compressed, if unsure record the verbatim statement.

## 4. Environment facts at session start (verified)

- LiteLLM proxy at `http://127.0.0.1:4000` (OpenAI `/v1/chat/completions` AND Anthropic `/v1/messages`).
- Models listed by `/v1/models`: `DeepSeek-Flash`, `MiniMax-M3`, `MiniMax-M3.1-Flash`,
  `MiniMax-M4`, `inkling-2-mini`, `local-image`, `local-stt`, `local-tts-kobold`, `local-tts-vibevoice`.
- `DeepSeek-Flash` on both API shapes works and returns `tool_calls` (with `reasoning_content`).
- `gh` authenticated as `Vality` with `repo` scope.
- Python 3.14.10 + uv 0.13.13 (uv available; system python is PEP 668-managed), Node 26.14, Go 1.27.
- Paseo 0.20.2 with a `plugin` command group; plugins live under `~/.paseo/plugins/`.
- Containers: no docker/podman/incus; `systemd-nspawn` present. 2.4 TB free on /home, 62 GB RAM.
- Outbound network works: PyPI, tiktoken encodings, DuckDuckGo HTML/lite (200).
- Benchmark: `agent-client-protocol` 1.1.0 (Python SDK, async, `import acp`), `mcp` 2.3.0,
  fastapi 0.168.1, uvicorn 0.58.0, sqlalchemy 2.1.10, aiosqlite, tiktoken 0.14.0, pytest 9.2.0.

## 5. Owner constraints in force (verbatim where stated)

- "Dispatch no more than 3 agents at once, do not assume an agent is back till you get a response."
- "work on this project autonamously … continue work untill I give an explicit stop, or the project is fully featured, tested both manually and automaticallty, with you actually using the app on the api for tests and inspecting logs and what happens, including all features described"
- "Write rich automated tests, but also test by using it yourself with agents plugged into Deepseek 4.1 flash, through this litellm on this box"
- "make a private github repo ro store it for now"
- "Treat this as a jam, but aim to get a polished, finished usable product."
- "reuse where you can unencumbered by licensing, though credit properly where you do so, liberally research online, and choose stacks and techs sensibly"
- M4 use: decide per call with the "would I ask a senior engineer this?" test; no fixed cap.
- "Document as we go, both in terms of user docs and technical docs."

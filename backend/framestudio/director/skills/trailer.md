---
name: trailer
title: Trailer
description: Plan a 30–60 second trailer — a hook, rising beats, a title card and a button — as a storyboard of short shots.
inputs:
  - name: length
    description: Seconds (30 to 60)
  - name: tone
    description: Thriller, comedy, drama…
tools: [read_brief, list_elements, cinema_options, compile_shot, read_shot_list, write_shot_list]
evals:
  - prompt: "/trailer 45 seconds, thriller"
    expect_tools: [read_brief, write_shot_list]
    forbid_tools: [generate_video]
---
Goal: a trailer storyboard that sells the project without telling the ending.

1. read_brief, list_elements and read_shot_list: the story, its people and any shots planned already (reuse their prompts where they fit).
2. Ask the user with ask_user only if tone or length are missing.
3. Structure: a hook (one striking image, 2–3 s); the world (3–4 shots); the problem (3–4 shots, faster); the turn (one held beat); a montage of rising tempo (5–8 shots of 1–2 s); a title card shot (plain background, room for text); a button (a short final beat). Shot lengths must add up to the asked length.
4. Write prompts with @handles and strong camera moves (#move; cinema_options lists them), contrasting framings shot to shot, and the tempo in the spec. Notes say the beat and any line of dialogue or sound.
5. write_shot_list with one scene per section (mode append, unless the user asked to replace), then list the shots with their lengths and total.

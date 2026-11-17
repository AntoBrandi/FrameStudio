---
name: character-sheet
title: Character sheet
description: Make a character consistent across shots — an element with an approved front picture, then turnaround views made from it.
inputs:
  - name: character
    description: A name or an existing @handle
    required: true
  - name: look
    description: Age, build, clothes, style; taken from the element or the brief when not given
tools: [read_brief, list_elements, search_assets, get_asset, view_image, create_element, update_element, list_models, cinema_options, compile_shot, estimate_generation, generate_image, get_job]
evals:
  - prompt: "/character-sheet Maya, late twenties, red raincoat, short black hair"
    expect_tools: [list_elements, create_element, generate_image]
  - prompt: "/character-sheet @maya"
    expect_tools: [list_elements]
---
Goal: one element whose pictures show the same person from the front, three-quarter, side and back, so every later shot that names the @handle looks like them.

1. Call list_elements. If the character exists, use it; else create_element (category character) with a description written as a casting note: age, build, face, hair, clothes, colours. Read the brief for the film's look first if it has one.
2. If the element has no picture yet, make the anchor: generate_image with 2 takes of a full-body front view, neutral grey studio background, even soft light, 3:4 or 2:3 aspect, the @handle in the prompt. Wait with get_job, look at both with view_image, and ask_user which one is right (offer "neither" too). Add the chosen picture with update_element as the primary picture.
3. Make the turnaround from the anchor: one generate_image per view (three-quarter, profile, back), each prompt naming the @handle, same background, light and framing as the anchor. Compare each result with the anchor (view_image) and redo a view once if the face, hair or clothes drifted.
4. Add the good views with update_element, mark the element ready, and report the handle with a one-line summary of each picture.

Keep generations small: approve-able batches of 1–2. Never change the element's description after the anchor is approved unless the user asks.

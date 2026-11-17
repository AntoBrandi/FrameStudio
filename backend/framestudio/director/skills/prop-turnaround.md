---
name: prop-turnaround
title: Prop turnaround
description: Make an object consistent — a prop element with front, side, back and top views on a neutral background.
inputs:
  - name: prop
    description: A name or an existing @handle
    required: true
tools: [list_elements, search_assets, view_image, create_element, update_element, compile_shot, estimate_generation, generate_image, get_job]
evals:
  - prompt: "/prop-turnaround a dented brass cigarette lighter with an engraved M"
    expect_tools: [list_elements, create_element, generate_image]
---
Goal: a prop element seen from all sides, so it does not change shape or markings between shots.

1. list_elements; reuse the prop or create_element (category prop) with a description of size, material, finish, colour and any marks or text on it.
2. Front view first on a plain mid-grey background, soft even light, product-shot framing, 1:1. Look at it (view_image); ask_user if it is right when the user gave details you had to guess.
3. Add it as the primary picture, then make side, back and top views naming the @handle, the same background and light. Redo once a view that changes the markings or proportions.
4. Add the views to the element, mark it ready, and list what each picture shows.

---
name: location-set
title: Location set
description: Make a location reusable — an element with an establishing wide, a reverse angle and detail inserts that agree with each other.
inputs:
  - name: location
    description: A name or an existing @handle
    required: true
  - name: time
    description: Time of day and weather
tools: [read_brief, list_elements, search_assets, view_image, create_element, update_element, cinema_options, compile_shot, estimate_generation, generate_image, get_job]
evals:
  - prompt: "/location-set an all-night diner on a wet highway, 3 a.m."
    expect_tools: [list_elements, create_element, generate_image]
---
Goal: a location element whose pictures cover the space, so shots set there keep its layout, materials and light.

1. list_elements; reuse an existing location with this name, or create_element (category location) whose description gives layout (where doors, windows, counters are), materials, colours, light sources and the time of day.
2. Establishing wide first: generate_image, 16:9, no people unless the brief needs them, eye-level, the @handle in the prompt. View it; if the user has not seen it, show it and ask_user whether it is the place.
3. With the wide approved and added as the primary picture (update_element), make: the reverse angle (looking back the other way), one medium of the main working area, and two inserts (a texture or prop that says where we are). Every prompt names the @handle and repeats the time of day and light.
4. Check each against the wide with view_image: same palette, same light direction, plausible geography. Add the keepers to the element and mark it ready.

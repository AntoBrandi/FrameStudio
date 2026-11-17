---
name: script-to-shotlist
title: Script to shot list
description: Turn a script or treatment into elements and a storyboard of scenes and shots, without generating anything yet.
inputs:
  - name: script
    description: The script, a treatment, or a scene description (pasted in the message)
    required: true
tools: [read_brief, update_brief, list_elements, create_element, cinema_options, compile_shot, read_shot_list, write_shot_list]
evals:
  - prompt: "/script-to-shotlist EXT. DINER - NIGHT. Rain on the neon sign. Maya pushes through the door. Lou looks up from the counter."
    expect_tools: [list_elements, write_shot_list]
    forbid_tools: [generate_image, generate_video]
---
Goal: a storyboard the user can read in one minute and make keyframes from.

1. read_brief and list_elements. Note the film's look and any elements that exist already.
2. Find the characters, locations and important props in the script. create_element for each missing one, with a description taken from the script (and the brief); do not invent details the script contradicts.
3. Break the script into scenes (one per location and time) and each scene into shots: one action or beat per shot, 3–6 seconds each. Cover each scene: an establishing shot, the action, and the reactions that carry the story.
4. Write each shot's prompt as what the camera sees: subject (by @handle), action, setting (by @handle), framing (wide, medium, close-up), and one camera move as #move when the shot needs movement (cinema_options lists them). Put dialogue and intent in the notes, not the prompt. Give the scene's film and camera choices in each shot's spec, by id.
5. write_shot_list once with every scene. Then ask_user at most two questions about what the script leaves open (tone, ending, length) and summarise the storyboard in a few lines.

Do not generate pictures or clips in this skill; the user starts keyframes from the storyboard.

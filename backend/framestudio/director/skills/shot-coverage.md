---
name: shot-coverage
title: Shot coverage
description: Cover one scene the way an editor needs it — master, mediums, close-ups, reverses and inserts — as planned shots added to the storyboard.
inputs:
  - name: scene
    description: The scene to cover (its title in the storyboard, or a description)
    required: true
tools: [read_brief, list_elements, cinema_options, compile_shot, read_shot_list, write_shot_list]
evals:
  - prompt: "/shot-coverage the booth scene: Maya and Lou talk over coffee"
    expect_tools: [read_shot_list, write_shot_list]
    forbid_tools: [generate_image, generate_video]
---
Goal: enough angles that the scene can be cut together without jumps.

1. read_shot_list and list_elements; find the scene, its characters and its location.
2. Plan the coverage, keeping the camera on one side of the action (the 180° line):
   - a master wide that holds the whole action;
   - a medium two-shot;
   - over-the-shoulder singles for each speaker, matched in size and lens;
   - close-ups for the turning points;
   - two or three inserts (hands, props, details) to cut on.
3. Give matched shots the same camera body, lens and focal length in their spec (cinema_options for ids); vary only framing. Use compile_shot on one prompt per framing to check what the model will be given.
4. write_shot_list with mode append and one scene holding the coverage (or replace when the user asked to redo the storyboard). Say which shots are essential and which are optional.

# Showcase: the three retake methods (tutorial)

A quick run through M1, M2 and M3 in Unreal, with the screenshots worth
taking at each step. About 20 minutes on V010. Engineering detail:
`docs/animation-export.md`, sections 15 and 17.

---

## Why three methods

The question: **how do you retake a Maya clip inside Unreal, on a layer,
without breaking it?** Each method answers a different worry.

| | **M1 Full control bake** | **M2 FK layer** | **M3 Retake window** |
|---|---|---|---|
| The idea | Put the clip back on the Kotsudo rig, on every frame | Put the clip on one FK control per bone | Play the bake; the Kotsudo rig takes over only on the frames you retake |
| Why we tried it | It's the direct answer: the animator gets the rig they had in Maya (IK, spaces, switches) | It's what everyone does today (Maya and MotionBuilder animation layers): the baseline to beat | M1 and M2 each give something up; this keeps the best of both |
| What it gives up | Heavy (a key on every control, every frame); Sequencer shows the rig's own 0.4–0.5 cm error everywhere | No IK: planting a hand means rotating three bones by hand | Two rigs to build; the blend at the window edges is steeper |
| Needs | FBX + `.anim.json` + Kotsudo rig | **FBX only** | FBX + `.anim.json` + Kotsudo rig |
| Build per clip | 3.4–3.9 s | 2.4–2.8 s | 4.3–4.9 s |

**The result:** the final clip is the same in all three. Every edit lands
100% (the IK hand 99.8%), nothing outside the edited limb moves, and an
empty layer gives back the bake exactly (0.0 cm). The methods differ in
**what the animator can grab**, not in the result.

**Which to use:** M2 for quick FK touch-ups on any clip. M3 to retake a
stretch with the full rig and leave the rest exactly as Maya made it. M1 when
the whole clip needs the rig.

---

## Before you start

- Unreal 5.6 with the Kotsudo menu in the main menu bar (it loads at editor
  start).
- The V010 clips exported from Maya, next to the rig FBX
  (`FBXs/murakami_v010`): `<clip>.anim.fbx` and `<clip>.anim.json`.
- Clips to use: **fk_body** (49 frames, FK, the clean demo) and
  **ikfk_switch** (for the IK hand; its spine and arms are in IK on frames
  0–20, so FK controls do nothing there).
- Open the Kotsudo Control Rig:
  `/Game/KotsudoProject/Python_Tests/SemanticRig_Reconstruction/Murakami/murakami_v010_CtrlRig`.
  Keep it open: M1, M3 and the menu read the rig from it.

> 📸 **Shot 1: the menu.** Click **Kotsudo** in the menu bar, hover
> **Animation > 2. Retake method** so the three methods show.

---

## Step 1: import the baked clips (once)

1. **Kotsudo > Animation > 1. Import baked clips...**
2. Leave *Every clip next to the rig FBX* ticked, click **OK**.
3. The Output Log says each clip was imported and checked against Maya's
   joints.

Result: `/Game/RigBuilder/Anims/<rig>/Clips/A_<rig>_<clip>`.

---

## Step 2: build the three retake sequences

Do all three on the same clips so they can be compared. For a fast run,
type `fk_body, ikfk_switch` in the *Clips* field each time.

**M1:** **Kotsudo > Animation > 2. Retake method > M1 Full control bake...**
Clips `fk_body, ikfk_switch`, keep *Add the Animator layer* and *Check*
ticked, **OK**.

**M2:** **... > M2 FK layer...** Same clips, **OK**. The first run also
makes the FK rig `CR_<rig>_FK` (in `<rig>/Rigs`).

**M3:** **... > M3 Retake window...** Same clips. Set the window:
- *First frame* `20`, *Last frame* `30`, *Ease frames* `3` (for fk_body).
- For ikfk_switch use `8` to `14`. Build it in a second run if you want a
  different window per clip.

Then **OK**.

> 📸 **Shot 2: the options window** of M3, with the window fields filled.
>
> 📸 **Shot 3: the Content Browser** on `/Game/RigBuilder/Anims/<rig>/Retakes`:
> `LS_<rig>_<clip>_FullBake`, `_FK`, `_Window` side by side.

---

## Step 3: retake by hand, one method at a time

Use the same edit in each one so the screenshots match: **turn the head
+10° on frames 20–30 of fk_body.**

For each sequence (`_FullBake`, `_FK`, `_Window`):

1. Double-click it in `Retakes` to open it in Sequencer.
2. Expand the Control Rig track. You see two layers: the **base** (locked,
   holds the clip) and **Animator** (empty, additive).
3. Make **Animator** the active section (right-click it; new keys go into
   the active section). Never key the base.
4. Select the head control in the viewport:
   - M1, M3: `C_HeadFK_CTL`
   - M2: `Head_FKC`
5. Go to frame 17, key it at 0. Go to frame 20, rotate it 10° on X and key
   it (S). Copy that key to frame 30, and key 0 again at frame 33.
   - M3 needs only the 10° key: its section already eases in over frames
     17–19 and out over 31–33.
6. Scrub. The head turns on top of the clip; everything else plays as Maya
   made it.

> 📸 **Shot 4 (x3): Sequencer + viewport** for each method on frame 25,
> the head turned. Tracks visible:
> - **M1:** one Kotsudo rig track, keys on every frame in the base.
> - **M2:** the FK rig track with a `_FKC` control per bone.
> - **M3:** two tracks; the Kotsudo rig section covers only frames 17–33 with
>   its ease ramps visible at both ends. **This is the best single image of
>   M3.**
>
> 📸 **Shot 5: the IK hand** (the one M2 can't do). Open
> `LS_<rig>_ikfk_switch_Window` (or `_FullBake`), select `L_ArmLeaf1IK_CTL`,
> move it 10 cm on X inside the window. The arm follows, the shoulder stays.
> For contrast, show M2's `_FK` with only bone controls: no IK handle to grab.

When you're done, delete the Animator keys (or undo) before Step 4: the
comparison needs empty layers.

---

## Step 4: the comparison in numbers (optional, ~1 min per clip)

1. Close Sequencer.
2. **Kotsudo > Help > Compare the three retake methods...**, Clips empty
   (every clip with an M3 sequence), **OK**.
3. It keys the four test edits (head +10°, arm 45° FK, hand 10 cm IK, empty
   layer) into each method, bakes them, measures them, and removes the keys.
4. The Output Log prints a summary table per clip (`[RetakeCompare]`
   lines). The full report: `FBXs/murakami_v010/<rig>.retake_compare.json`.

> 📸 **Shot 6: the Output Log** with the `[RetakeCompare]` table.

---

## Step 5: use the retake outside Sequencer (optional)

Only needed for an Animation Blueprint or a Montage.
**Kotsudo > Animation > 3. Bake retakes to Anim Sequences...** writes
`A_<rig>_<clip>_<method>_Final` to `<rig>/Final`: the bake plus the Animator
layer's change, exact.

---

## If something goes wrong

| What you see | Why | Do |
|---|---|---|
| "Open the Kotsudo Control Rig" | M1, M3 and the compare read the rig from the open Control Rig | Open `murakami_v010_CtrlRig` |
| No Animator layer on a sequence | Sequencer was busy when the layer was due | Close Sequencer and run the method again |
| A head or arm FK edit does nothing on ikfk_switch | That part is in IK on frames 0–20 | Use the IK control, or fk_body |
| The bake plays frame 0 only | A bake ran while Sequencer showed another sequence | Close Sequencer, run again |
| The compare skips a method | Its Animator layer already has keys | Delete them, run again |

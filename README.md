# 🏹 Recurve Buddy

An Olympic recurve archer who lives on your Windows 11 taskbar. He wanders around, does idle tricks, and shoots at targets, at your windows or at your cursor. You can also take the bow yourself or play a full Olympic set-system match against a rival.

Everything is drawn procedurally with PyQt6 (vector shapes and 2-bone IK). There are no image assets.

## Features

- **Archer animation:**
  - nocks arrows from a hip quiver
  - square stance, with the draw to an anchor under the chin
  - a clicker and release, then the bow rolls out of the hand into the finger sling
- **Recurve bow:** the braced "D" shape with forward-curling tips, a long-rod stabiliser and V-bars. It sits on a horizontal ground stand while he rests.
- **Idle life:**
  - walks around, sits and dozes, stretches, plucks the string
  - checks the wind with a grass toss, inspects arrows
  - rehearses the shot, drinks water, ties his shoelaces
- **Practice mode:** double-click the archer, then drag to draw and release to shoot, with an optional aim guide.
- **Olympic matches:**
  - a set-system match against a rival, at three difficulty levels
  - or watch an AI-vs-AI duel
- **Targets:**
  - a small one on the taskbar, or a big floating one
  - face-on, or a side view with a zoomed score inset
- **Wind** affects arrows and is shown by drifting grass.
- **Stays out of the way:**
  - click-through everywhere except the archer
  - hides when an app is full-screen
  - hide for 10 minutes, or **hide until you bring him back** from the tray icon
- **Lightweight:** about 7–8% of one CPU core, thanks to an adaptive frame rate and partial repaints.
- **Customisation:** team kits, size, sounds, and an option to start with Windows.

## Run it

Requires Windows 10/11 and Python 3.10+.

```powershell
pip install -r requirements.txt
pythonw recurve_buddy.py
```

You can also double-click `Start Recurve Buddy.cmd`.

## Controls

| Action | How |
| --- | --- |
| Menu | Right-click the archer, or click the target icon in the tray |
| Shoot yourself | Double-click the archer, then drag back and release (Esc cancels) |
| Hide | Menu → *Take a break (10 min)* or *Hide until I bring him back* |
| Bring him back | Tray icon → *Bring him back*, or double-click the tray icon |
| Start with Windows | Menu → Settings → *Start with Windows* |

Settings and stats are saved in `%APPDATA%\RecurveBuddy\settings.json`.

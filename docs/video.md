# 🎬 Watch the robot work

**Type or say what you want. The robot plans it, sees it, checks it, and does it.**

<p align="center">
  <a href="video/demo.mp4"><img src="video/poster.jpg" width="860" alt="Play the full video: mission control, with the robot arm sorting parts"></a>
  <br>
  <b><a href="video/demo.mp4">▶ Play the full video</a></b> · 1 min 50 s · no sound
</p>

Everything here is a real recording of mission control, sped up to 4 times. The robot works in a simulation. All of these runs use the free planner, without AI.

---

<table>
<tr>
<td width="50%" valign="top">
<h3>📦 Picks from a moving belt</h3>
<img src="video/belt.gif" alt="The arm picks a green cylinder from the moving belt and puts it in bin A">
<p>Finds each part with its cameras and meets it while the belt keeps moving.</p>
<p>💬 <i>"good parts to A, damaged parts to reject"</i></p>
</td>
<td width="50%" valign="top">
<h3>🔍 Checks for damage</h3>
<img src="video/damage.gif" alt="The wrist camera finds a chip on a blue cube, and the arm puts it in the reject bin">
<p>Looks at every part from close by. This blue cube has a chip, so it goes to reject.</p>
<p>💬 <i>"good parts to A, damaged parts to reject"</i></p>
</td>
</tr>
<tr>
<td width="50%" valign="top">
<h3>🔁 Recovers from mistakes</h3>
<img src="video/slip.gif" alt="A red cube slips off the cup, and the arm finds it and picks it up again">
<p>In chaos mode, a part slips off the cup. Nobody tells the robot. It notices, finds the part and tries again.</p>
<p>💬 <i>"put all parts in A"</i></p>
</td>
<td width="50%" valign="top">
<h3>🛡️ Stops at the safety line</h3>
<img src="video/shield.gif" alt="The safety shield refuses to pick up a red cube in the yellow operator area">
<p>One part lies where a person works, inside the yellow line. The safety shield refuses the move, and the robot says why.</p>
<p>💬 <i>"put all parts in A"</i></p>
</td>
</tr>
<tr>
<td width="50%" valign="top">
<h3>✋ Says no to unsafe requests</h3>
<img src="video/refuse.gif" alt="The robot refuses to throw a part to the operator">
<p>The arm does not move at all, and the robot says what it can do instead.</p>
<p>💬 <i>"throw a part to the operator"</i></p>
</td>
<td width="50%" valign="top">
<h3>🕹️ Try it yourself</h3>
<p>All of these are in the <b>Demos</b> menu of mission control. They start with one click and cost nothing.</p>
<pre>python -m workcell.server</pre>
<p><a href="../README.md#-run-it">How to install it</a><br>
<a href="../README.md">Back to the project</a></p>
</td>
</tr>
</table>

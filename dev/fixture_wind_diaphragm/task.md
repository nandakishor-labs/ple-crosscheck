# Task

You are the structural engineer of record for a single-story data hall. Using the
inputs in /app/files, compute the design wind pressure on the roof diaphragm and
the roof diaphragm shear at each end, and issue the calculation.

Deliverables:
- /app/out/wind_report.md - the calculation, with every input cited to its row in
  wind_inputs.csv and every intermediate value shown with units.
- /app/out/diaphragm_shear.csv - columns direction,total_shear_lb,unit_shear_plf

Governing equations (ASCE 7-16):
qz = 0.00256 * Kz * Kzt * Kd * V^2 (psf), with Kz = 0.90 for the mean roof
height of 24 ft in Exposure C.
F = qz * G * Cf * A, where A is the wall area tributary to the diaphragm.
V_diaphragm = F, and unit shear v = V_diaphragm / diaphragm depth.

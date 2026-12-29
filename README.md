# UK Flood Sandbox

Draw an area almost anywhere in England, Wales, Scotland or Northern Ireland, design a flood scenario (rain,
rivers, tides and storm surges, a burst water main, a blocked culvert) and run it with a two-dimensional surface
water model on your own computer. Watch the water in 3D, try out 40 measures (flood defences,
natural flood management, sustainable drainage and property flood resilience), bring in your own drainage network
or buildings (IFC models, laser or drone point clouds, phone scans), and compare the results: depths, hazard to
people, buildings, roads and key sites affected, water getting into buildings, and indicative damage.

![3D view of Jesmond Vale, Newcastle, an hour into a flood, with the measures bar above it and an added building marked](docs/images/3d-view.png)

> **Important.** Results are indicative and come from a simplified model: no sewer network unless you import one,
> many river beds are assumed, and how water gets into buildings rests on published but limited evidence. Use them
> to explore scenarios, teach and compare options, **not** to judge the flood risk of a particular property or to
> support planning decisions. For official flood risk information see the national flood maps of the Environment
> Agency, Natural Resources Wales, SEPA and DfI Rivers.

## What it does

- **Anywhere in the UK**: terrain from national LiDAR (Environment Agency, Welsh Government, Scottish Remote
  Sensing Portal, DfI and OSNI), buildings, roads and land cover from OpenStreetMap, rivers and flood defences,
  prepared automatically in a few minutes.
- **Floods from rain, rivers and the sea**: designed storms (even, early, middle or late peak) or your own
  pattern, drawn on a graph or pasted, over up to 72 hours, river flood waves of up to 3,000 m³/s entering across the channel's width, burst mains, and
  26 tidal estuaries driven by recorded or synthetic tides, with gauged river flows where available.
- **Measures**, chosen from a bar above the 3D view in four kinds, each following a published UK catalogue, then
  compared against the same storm without them:
  - *Flood defences* (Environment Agency flood defence asset types, plus other engineered works): walls,
    embankments, demountable barriers, timed or level-triggered flood gates, raised kerbs, channel deepening,
    pumps, culvert upsizing and de-culverting.
  - *Natural flood management* (the Environment Agency's 2024 Working with Natural Processes evidence directory),
    in its four groups: river and floodplain (leaky barriers, woody debris dams, beavers, floodplain reconnection,
    offline storage areas, river restoration with a new winding course); woodland (tree planting, cross-slope,
    riparian and floodplain woodland); run-off (hedges and buffer strips, soil management, run-off attenuation
    features, gully blocking); and coast and estuary (saltmarsh and mudflats, submerged vegetation, managed
    realignment, beach nourishment or dunes).
  - *Sustainable drainage* (CIRIA SuDS Manual C753): permeable surfaces, rain gardens, swales, infiltration
    trenches, green and blue roofs, water butts, basins, retention ponds and wetlands, storage tanks.
  - *Property flood resilience* (CIRIA Code of practice C790): for whole neighbourhoods, flood doors and guards
    (resistance, up to 0.6 m) and resilient repairs (recoverability); and for one added building, a property
    survey (airbricks, walls, drains) with measures fitted route by route: flood doors or guards on each door,
    window guards, airbrick covers, wall sealant, non-return valves and a sump pump.

  Each measure's settings have defaults from the literature where it gives one and stated assumptions where it
  doesn't, and every one can be changed.
- **Drainage networks**: import sewers or drains from a SWMM file (InfoWorks ICM, SewerGEMS, PCSWMM) or GIS
  layers (GeoPackage, shapefiles, ArcGIS file geodatabase), including weirs, flow controls, pumps and storage,
  and open channels (streams and ditches described by transects). SWMM files in US units are converted to metres.
  Every file is checked first: problems that must be fixed at source stop the import, and any repair the app
  offers needs your consent. Manholes are coupled to the surface through gullies and covers (solid, grated or
  sealed), open channels carry the part of the channel the LiDAR can't see, and results show what the network
  took in, spilled and carried away.
- **Your own culverts and defences**: add a GeoJSON, GeoPackage or zipped shapefile of culverts (with sizes) or
  defences (with crest levels), such as a council's records, in Area data. In England and Wales culverts from the
  Environment Agency's River Obstacles inventory are added automatically where OpenStreetMap misses them.
- **Your own buildings**: add a building from an IFC model, a point cloud (LAS, LAZ, E57, XYZ, PTS, CSV) or a
  mesh from a phone scan or photogrammetry (OBJ, PLY, GLB, glTF), or click a building on the map to replace it.
  Georeferenced files land in place; others are dragged and rotated on the map, and phone scans are levelled on
  the LiDAR. Doors and windows come from the IFC model, or are marked by clicking the scan in 3D.
- **Water getting into buildings**: room by room (or per storey for scans), through outside doors that leak at
  rates measured in laboratory tests of UK doors, open doors, doors that give way, breaking windows and door
  barriers, and, where the building's survey records them, airbricks, brick walls seeping at measured rates and
  drains backing up from an imported sewer; spreading through internal doors and draining out again. Each building
  gets a report: water at each door against its threshold, depth in each room over time, indicative damage, a
  warning when the water outside rises high enough above the water inside for cavity walls to be at risk, whether
  to keep water out or let it in, what suits each wet room, and how long there is to act after a warning.
- **Results**: depth over time, maximum depth and speed, hazard to people (Defra/EA method), buildings, roads and
  key sites affected, indicative damage (JRC depth-damage functions), a comparison with the EA national
  surface-water map, and a "difference" view between runs.
- **Water balance diagram**: after a run, the run's sources, runoff surfaces, pathways and measures, and outflows,
  losses and storage (after the source-pathway-receptor model), with its volumes; downloadable as a picture or as
  an editable draw.io file.
- **3D view**: the model's own terrain with buildings whose roofs (gabled, hipped or flat, sloping with the
  street) are fitted to the LiDAR surface model, trees from the same survey, the measures you draw, and the water
  at each moment, shallow water fading out so thin films don't hide the ground.
- **Outputs**: a one-page PDF report, MP4 videos, GeoTIFF and GeoPackage layers (in British National Grid or
  another coordinate system by EPSG code), the full time series as CF NetCDF, for QGIS, ArcGIS or Python, and a
  3D model of the run (glTF, with a 3D Tiles tileset placing it on the globe for Cesium, QGIS 3D or ArcGIS).

<p>
  <img src="docs/images/results.png" width="32%" alt="Results window: flood extent, depths, hazard and what the drainage network took in">
  <img src="docs/images/building-report.png" width="32%" alt="Building report: water at each door against its threshold, inside each room, and the property resilience advice">
  <img src="docs/images/drainage-check.png" width="32%" alt="Drainage import check: repairs offered for the user to accept">
</p>

*Left to right: a run's results, the report for an added building (water at each door and inside each room, and
what suits each room and how long there is to act), and the check of an imported drainage network (repairs need
your consent).*

## Getting started

Requirements: Windows, macOS or Linux; Python 3.10 to 3.13 (not 3.14 yet); an internet connection for the
data downloads.

1. Download or clone this repository.
2. Start it:
   - **Windows:** double-click `UK Flood Sandbox.pyw`. It opens without a console window if Python came from
     python.org (the Microsoft Store Python may not open `.pyw` files; use `start_windows.bat` then).
   - **macOS:** double-click `UK Flood Sandbox`. If you downloaded the zip rather than cloning, run
     `./start_mac_linux.sh` once in Terminal first: macOS marks downloaded apps, and the script clears that mark so
     the app opens from this folder.
   - **Linux:** run `./start_mac_linux.sh`. The loading page then offers to add the sandbox to your applications menu.

   Your browser opens at once on a loading page while the sandbox gets ready. The first start creates a Python
   environment and installs the dependencies, which takes a few minutes. On Windows the page offers a desktop and
   Start menu shortcut.
3. The page then switches to the app, with a preconfigured scenario (the Jesmond Vale in Newcastle upon Tyne) that
   is ready to run; use **New area** to draw your own.

<img src="docs/images/loading-page.png" width="70%" alt="The loading page: rain falling on terrain contour lines, water pooling in the valleys, and the start-up steps with the current one highlighted">

The app runs a local web server that only accepts connections from your own computer. On first start it
measures your computer's speed in the background (about a minute) to size its run-time estimates. It stops on its
own once you close its last browser tab (after any simulation in progress has finished).

`start_windows.bat` and `./start_mac_linux.sh` start the same way but show the log in a console window, which helps
when something goes wrong. Logs are always written to `logs/`.

**Updating.** On each start the loading page checks GitHub for a newer release and asks whether to update. A
clone is updated with `git pull` (not if you have local edits); a downloaded copy is replaced from the release zip,
keeping your drawn areas, results, `settings.json` and the Python environment. New dependencies are installed
automatically.

**Using the app.**

- **Design a scenario** sets the storm, rivers, tide, burst main, culvert, ground condition, drainage network
  and how added buildings' doors and windows behave; the run takes a few minutes for about 1 km².
- **Area data** in the side panel (Manage) holds the drainage network and added buildings for the area: import,
  replace, show or remove them, and mark doors and windows on scans.
- **3D view**: drag to rotate; right-drag, Shift-drag or the arrow keys to move; the mouse wheel zooms where you
  point. Added buildings carry a labelled pin, and **Go to** jumps to one.
- **Measures** are in the bar above the 3D view: pick a kind, then (for natural flood management) a group, then a
  measure, and draw it on the model; **Back** goes up a level and **Placed** lists what you have drawn. Hover over
  a tile for what it does and where its defaults come from. **This building**, under property resilience, holds
  the survey and fitted measures for an added building.

  <img src="docs/images/measures-bar.png" width="60%" alt="The measures bar: the four kinds of measure, the natural flood management groups, and the river and floodplain measures">
- **Results** lists everything a run measured, with a **Building** tab for each added building.

**Optional: river flows in Wales.** Recorded runs on Welsh estuaries can use Natural Resources Wales river
levels. Get a free key at https://api-portal.naturalresources.wales/, copy `settings.example.json` to
`settings.json` and add the key.

## How it works, briefly

The surface is a regular grid of 1 to 10 m cells split into triangles, solved by the OpenSWMM 6 two-dimensional
engine. Estuaries are one-dimensional SWMM models from the tidal limit to a tide gauge, whose levels drive the
area's river boundaries; saltmarsh and submerged vegetation make their reaches rougher. Measures are built into
each run's copy of the mesh (raised or lowered ground, rougher or more absorbent ground cover), added as linked
one-dimensional elements (tanks, pumps, gates, openings under leaky barriers and dams, culverts, narrow streams),
or change what runs off roofs; their rules are in `measures.py`. Imported drainage networks and the insides of added
buildings are one-dimensional too, linked to the surface cells they sit on. Every run checks its water balance.
Details, assumptions, sources and test results: [docs/technical-notes.md](docs/technical-notes.md).

## Main limitations

- No sewer or drainage network unless you import one (see [Drainage networks](docs/technical-notes.md#drainage-networks));
  roofs drain to the ground beside each building. Without a network, small, frequent storms flood more than they
  would in reality. Imported networks start empty (no foul or dry-weather flow), and gully capacities, cover
  openings and chamber sizes are assumptions unless the data gives them. House drains back up into added buildings
  only where a network is imported.
- Streams and ditches are only as deep as the LiDAR sees them: their beds below the water surface on the survey
  day, and channels narrower than a cell, are missing unless imported as open channels. Imported channels exchange
  water with the surface at nodes about two cells apart, and the size of that exchange is an assumption.
- Water entering buildings rests on limited evidence: door leakage, window behaviour, and wall failure based on an analysis of modern English homes (see the technical notes for
  the sources). Airbricks are modelled only where a survey records them, with an assumed opening, and stairs are
  not modelled. For buildings without a model of their own, property resilience changes the damage estimate,
  judged against the water on the ground beside them, not the water inside.
- Many measure settings have no published figure and use stated assumptions (for example the leak of a beaver
  dam, the opening of an airbrick, the roughness of saltmarsh); each says so where it is set. Openings under leaky
  barriers are capped for a stable model, so a large gap passes less than it would, and the barrier holds back
  slightly more.
- Streams narrower than a cell (de-culverted streams and new river courses) are one-dimensional channels at their
  real width. New courses exchange water with the floodplain along their length; de-culverted streams only spill
  out along it, and take water back at their ends.
- There are no waves: beach nourishment and dunes count only for their height, and reefs are not included.
- Phone scans have no real heights: they are levelled on the LiDAR, so their levels are only as accurate as it is.
  Unclassified scans may include trees or walls touching the building.
- River beds of most estuaries are assumed; except four (Thames, Humber, Severn, Exe) that are calibrated against tide gauges.
  Several estuaries use a tide gauge some distance away.
- Flood defence data is incomplete in places (England and Wales) and absent in Scotland and Northern Ireland.
- Import of drainage, IFC and scan files may raise cases the checks don't yet cover. Reports of these are very welcome.
- The engine is an alpha release (OpenSWMM 6.0.0a4), pinned in `requirements.txt`.

## Documentation

- [Technical notes](docs/technical-notes.md): methods, data sources, assumptions and tests in detail.
- [Validation so far](docs/validation.md): what has been checked and what has not.
- [Third-party data and software](NOTICE): licences and attribution.
- [AI usage](AI_USAGE.md): how generative AI was used in developing the software.

## Citing

If you use the software, please cite it as described in [CITATION.cff](CITATION.cff).

## Contributing

Bug reports, questions and contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) and the
[code of conduct](CODE_OF_CONDUCT.md).

## Licence and acknowledgements

The code is released under the Apache License 2.0 ([LICENSE](LICENSE)). Data used by the app remains under its
providers' licences; see [NOTICE](NOTICE). The two-dimensional model is the OpenSWMM 6 engine (HydroCouple,
Apache-2.0). Contains public sector information licensed under the Open Government Licence v3.0. Map data
(c) OpenStreetMap contributors.

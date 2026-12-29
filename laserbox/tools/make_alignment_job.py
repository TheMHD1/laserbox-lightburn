"""Camera to beam alignment files. Reads and writes local files only.

    make_alignment_job.py job --material acrylic --thickness 3 --out DIR/align
    make_alignment_job.py fit --job DIR/align.json --grid points.json \\
        --photo photo.jpg 3 --out DIR/beam.json
    make_alignment_job.py lines --grid points.json --photo photo.jpg 3 --line 235 135 255 135

"job" writes align.gcode and align.json. Nothing is uploaded or started: open the
G-code in LightBurn, or hand it to the live driver, with someone at the machine.
"""
import argparse
import dataclasses
import json
from pathlib import Path

from laserbox.camera import CameraError
from laserbox.grid_camera import GridCamera
from laserbox.live_job import JobError, convert
from laserbox.shop import align


def job(args):
    marks = align.plan_marks(args.sheet, args.at, columns=args.columns, rows=args.rows)
    text = align.job_gcode(marks, args.material, power=args.power, speed=args.speed)
    ready = convert(text, args.thickness)
    left, top = args.at or [(b-s)/2 for b, s in zip(align.BED, args.sheet)]
    args.out.with_suffix(".gcode").write_text(text, encoding="ascii")
    args.out.with_suffix(".json").write_text(json.dumps(
        {"sheet": args.sheet, "at": [left, top], "material": args.material,
         "marks": [dataclasses.asdict(m) for m in marks]}, indent=1), encoding="ascii")
    print(f"{len(marks)} marks, {ready.summary(args.thickness)}")
    print(f"Lay the sheet flat with its top left corner at X{left:g} Y{top:g}, within 5 mm.")
    for note in ready.warnings:
        print("Note:", note)


def views(args):
    grid = GridCamera.load(args.grid)
    for path, thickness in args.photo:
        thickness = float(thickness)
        yield grid, path, thickness, align.corrected_view(Path(path).read_bytes(), grid, thickness)


def fit(args):
    marks = [align.Mark(**m) for m in json.loads(args.job.read_text())["marks"]]
    found = []
    for grid, _, thickness, view in views(args):
        found += align.find_marks(view, marks, thickness)
    for f in found:
        print(f"{f.name} {f.thickness:g} mm:", f.reason or
              f"off by X{f.photo[0]-f.bed[0]:+.2f} Y{f.photo[1]-f.bed[1]:+.2f} mm, "
              f"scatter {f.spread:.2f} mm")
    beam = align.fit(found, grid.grid_id)
    status = beam.describe()
    for item in beam.rejected:
        print(f"Rejected {item['name']}: {item['reason']}")
    print(f"Before: {beam.residuals['before_rms']:.2f} mm typical, "
          f"{beam.residuals['before_max']:.2f} mm at worst.")
    print(f"Left-out error by model, mm: {beam.trials}")
    print(status["text"], status["height"]["text"], sep="\n")
    beam.save(args.out)


def lines(args):
    for _, path, _, view in views(args):
        for x0, y0, x1, y1 in args.line:
            name = f"{Path(path).name} X{x0:g} Y{y0:g} to X{x1:g} Y{y1:g}:"
            try:
                r = align.measure_line(view, (x0, y0), (x1, y1))
                print(name, "read X{:.2f} Y{:.2f} to X{:.2f} Y{:.2f},".format(*r.start, *r.end),
                      f"scatter {r.spread:.3f} mm")
            except align.AlignError as exc:
                print(name, exc)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    p = commands.add_parser("job", help="write the marking job")
    p.add_argument("--sheet", type=float, nargs=2, default=[300., 200.], metavar=("W", "H"))
    p.add_argument("--at", type=float, nargs=2, metavar=("X", "Y"),
                   help="top left of the sheet on the bed, centred by default")
    p.add_argument("--columns", type=int, default=5)
    p.add_argument("--rows", type=int, default=4)
    p.add_argument("--material", choices=align.MATERIALS, default="acrylic")
    p.add_argument("--thickness", type=float, required=True)
    p.add_argument("--power", type=float, help="percent")
    p.add_argument("--speed", type=float, help="mm/s")
    p.add_argument("--out", type=Path, required=True, help="path without a suffix")
    p.set_defaults(run=job)
    for name, run, text in (("fit", fit, "measure the marks and save the correction"),
                            ("lines", lines, "measure straight lines of any job")):
        p = commands.add_parser(name, help=text)
        p.add_argument("--grid", type=Path, required=True, help="this machine's points.json")
        p.add_argument("--photo", nargs=2, action="append", required=True,
                       metavar=("JPEG", "THICKNESS"), help="repeat for other thicknesses")
        if name == "fit":
            p.add_argument("--job", type=Path, required=True)
            p.add_argument("--out", type=Path, required=True)
        else:
            p.add_argument("--line", type=float, nargs=4, action="append", required=True,
                           metavar=("X0", "Y0", "X1", "Y1"))
        p.set_defaults(run=run)
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except (align.AlignError, CameraError, JobError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

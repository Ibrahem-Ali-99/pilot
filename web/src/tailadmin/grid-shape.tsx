import grid from "./grid-01.svg"

export default function GridShape() {
  return (
    <>
      <div aria-hidden className="absolute end-0 top-0 -z-1 w-full max-w-62.5 xl:max-w-112.5">
        <img width={540} height={254} src={grid} alt="" />
      </div>
      <div aria-hidden className="absolute start-0 bottom-0 -z-1 w-full max-w-62.5 rotate-180 xl:max-w-112.5">
        <img width={540} height={254} src={grid} alt="" />
      </div>
    </>
  )
}

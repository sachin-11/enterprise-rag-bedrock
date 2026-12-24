import Image from "next/image";

// To show a real screenshot, put the file in frontend/public and set for example:
//   const SCREENSHOT = { src: "/product-preview.png", width: 1600, height: 1000 };
const SCREENSHOT: { src: string; width: number; height: number } | null = null;

/** The chat screen in a window frame. Draws its outline until SCREENSHOT is set. */
export function ProductPreview() {
  const screenshot = SCREENSHOT as { src: string; width: number; height: number } | null;
  return (
    <div className="w-full overflow-hidden rounded-xl border border-gray-200 bg-white shadow-lg">
      <div aria-hidden="true" className="flex gap-1.5 bg-slate-900 px-4 py-3">
        <span className="h-2.5 w-2.5 rounded-full bg-slate-600" />
        <span className="h-2.5 w-2.5 rounded-full bg-slate-600" />
        <span className="h-2.5 w-2.5 rounded-full bg-slate-600" />
      </div>
      {screenshot ? (
        <Image {...screenshot} priority className="h-auto w-full" alt="A chat answer with its sources listed below it" />
      ) : (
        <Outline />
      )}
    </div>
  );
}

function Outline() {
  return (
    <div aria-hidden="true" className="flex h-64 sm:h-80">
      <div className="hidden w-44 shrink-0 space-y-3 bg-slate-800 p-4 sm:block">
        <div className="h-8 rounded-md bg-slate-600" />
        <div className="h-3 w-3/4 rounded bg-slate-700" />
        <div className="h-3 w-5/6 rounded bg-slate-700" />
        <div className="h-3 w-2/3 rounded bg-slate-700" />
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-4 bg-gray-50 p-4 sm:p-6">
        <div className="h-9 w-2/5 self-end rounded-2xl bg-blue-600" />
        <div className="w-4/5 space-y-2.5 rounded-2xl border border-gray-200 bg-white p-4">
          <div className="h-2.5 w-full rounded bg-gray-200" />
          <div className="h-2.5 w-11/12 rounded bg-gray-200" />
          <div className="h-2.5 w-3/5 rounded bg-gray-200" />
          <div className="flex gap-2 pt-2">
            <div className="h-6 w-24 rounded-md border border-blue-200 bg-blue-50" />
            <div className="h-6 w-24 rounded-md border border-blue-200 bg-blue-50" />
          </div>
        </div>
        <div className="mt-auto h-10 rounded-lg border border-gray-300 bg-white" />
      </div>
    </div>
  );
}

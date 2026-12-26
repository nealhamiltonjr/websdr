/** Fill value for history rows that have no data yet.
 *
 *  Slice-144 shipped a sideways row-shifting scheme for retunes;
 *  slice-146 removed it (void wedges / smeared ribbons on every
 *  click-tune — see WaterfallRenderer.alignHistory). Only the
 *  empty sentinel remains, used when the sample rate changes. */
export const EMPTY_DB = -200;

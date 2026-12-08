import {
  Component,
  ElementRef,
  OnDestroy,
  OnInit,
  computed,
  effect,
  inject,
  signal,
  viewChild,
} from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import {
  Subject,
  catchError,
  debounceTime,
  distinctUntilChanged,
  map,
  of,
  switchMap,
  tap,
} from 'rxjs';
import {
  BasemapId,
  BasemapOption,
  MapComponent,
  MapPick,
  availableBasemaps,
  formatLonLat,
} from './map/map';
import { NominatimPlace, NominatimResponse, NominatimResult } from './nominatim';

/** Nominatim API through the demo container's nginx proxy (see nginx.conf) */
const SEARCH_URL = '/nominatim/search';
const REVERSE_URL = '/nominatim/reverse';
const MIN_QUERY_LENGTH = 3;
const MAX_RESULTS = 10;
/** keep the reverse lookups at the public rate limit (1 req/s) */
const REVERSE_DEBOUNCE_MS = 300;
/**
 * Nominatim reverse `zoom`: 3 = country ... 18 = building/POI. Passing the map
 * zoom straight through is too coarse (a z7 click answered "Masovian
 * Voivodeship", a trans-border forest click answered "Slovakia"), so aim a few
 * levels below the map scale and never go coarser than a district.
 */
const REVERSE_ZOOM_OFFSET = 4;
const REVERSE_ZOOM_MIN = 10;
const REVERSE_ZOOM_MAX = 18;

/** address components worth showing, in reading order (Nominatim keys) */
const ADDRESS_FIELDS: ReadonlyArray<[string, string]> = [
  ['house_number', 'House'],
  ['road', 'Road'],
  ['city_block', 'Block'],
  ['neighbourhood', 'Neighbourhood'],
  ['quarter', 'Quarter'],
  ['suburb', 'Suburb'],
  ['hamlet', 'Hamlet'],
  ['village', 'Village'],
  ['town', 'Town'],
  ['city', 'City'],
  ['municipality', 'Municipality'],
  ['county', 'County'],
  ['state', 'State'],
  ['postcode', 'Postcode'],
  ['country', 'Country'],
];

interface AddressRow {
  label: string;
  value: string;
}

interface ReverseOutcome {
  place: NominatimPlace | null;
  failed: boolean;
}

@Component({
  selector: 'app-root',
  imports: [MapComponent],
  templateUrl: './app.html',
  styleUrl: './app.scss',
})
export class App implements OnInit, OnDestroy {
  protected readonly results = signal<NominatimResult[]>([]);
  protected readonly loading = signal(false);
  protected readonly failed = signal(false);
  protected readonly searched = signal(false);
  protected readonly basemap = signal<BasemapId>('offroad');
  /**
   * switcher entries this deployment can render - resolved once at startup
   * (see availableBasemaps); the initial value keeps the first paint stable
   */
  protected readonly basemaps = signal<ReadonlyArray<BasemapOption>>([]);
  protected readonly map = viewChild(MapComponent);
  /** mobile sidebar drawer; on desktop the sidebar is always docked (see app.scss) */
  protected readonly drawerOpen = signal(false);

  /** last point picked on the map (click or search result) */
  protected readonly picked = signal<MapPick | null>(null);
  /** what Nominatim says is there */
  protected readonly location = signal<NominatimPlace | null>(null);
  protected readonly locating = signal(false);
  protected readonly located = signal(false);
  protected readonly locationFailed = signal(false);

  /** "lat° N, lon° E" of the picked point, same rendering as the map readout */
  protected readonly pickedCoordinates = computed(() => {
    const pick = this.picked();
    return pick ? formatLonLat(pick.lon, pick.lat) : '';
  });

  protected readonly addressRows = computed<AddressRow[]>(() => {
    const address = this.location()?.address;
    if (!address) {
      return [];
    }
    return ADDRESS_FIELDS.filter(([key]) => address[key]?.trim()).map(([key, label]) => ({
      label,
      value: address[key],
    }));
  });

  /**
   * "leisure · stadium". Administrative boundaries are skipped: most reverse
   * hits for villages and towns are their boundary polygon, and "boundary ·
   * administrative" says nothing the address rows don't already say.
   */
  protected readonly typeBadge = computed(() => {
    const place = this.location();
    if (!place?.category || place.category === 'boundary') {
      return '';
    }
    return place.type && place.type !== place.category
      ? `${place.category} · ${place.type}`
      : place.category;
  });

  private readonly http = inject(HttpClient);
  private readonly queries = new Subject<string>();
  private readonly picks = new Subject<MapPick>();
  private readonly basemapSelect = viewChild<ElementRef<HTMLSelectElement>>('basemapSelect');

  constructor() {
    // the option list arrives asynchronously (availableBasemaps), so a plain
    // [value] binding can be applied before the <option>s exist and leave the
    // select showing the first entry. Re-assert the value after every render.
    effect(() => {
      const select = this.basemapSelect()?.nativeElement;
      const id = this.basemap();
      // re-rendering the <option>s (the list resolves asynchronously) resets
      // the select to the first entry, and that alone does not change any
      // signal the lines above read - so depend on the list too.
      this.basemaps();
      if (select && select.value !== id) {
        select.value = id;
      }
    });
  }

  ngOnInit(): void {
    // which basemaps this deployment actually serves: a deployment may run
    // with or without renderd, and with any subset of the GL styles.
    // Never show an entry that would paint a blank canvas.
    void availableBasemaps().then((options) => {
      if (options.length === 0) {
        return;
      }
      this.basemaps.set(options);
      if (!options.some((option) => option.id === this.basemap())) {
        this.basemap.set(options[0].id);
      }
    });

    this.queries
      .pipe(
        debounceTime(400),
        distinctUntilChanged(),
        tap((term) => this.loading.set(term.trim().length >= MIN_QUERY_LENGTH)),
        switchMap((term) => this.search(term)),
      )
      .subscribe((results) => {
        this.results.set(results);
        this.loading.set(false);
      });

    // switchMap cancels the previous lookup, so rapid clicks stay <= 1 req/s
    this.picks
      .pipe(
        debounceTime(REVERSE_DEBOUNCE_MS),
        tap(() => {
          this.locating.set(true);
          this.located.set(false);
          this.locationFailed.set(false);
          this.location.set(null);
        }),
        switchMap((pick) => this.reverse(pick).pipe(map((outcome) => ({ pick, ...outcome })))),
      )
      .subscribe(({ pick, place, failed }) => {
        // a newer pick (or a clear) superseded this answer
        if (this.picked() !== pick) {
          return;
        }
        this.locating.set(false);
        this.located.set(true);
        this.locationFailed.set(failed);
        this.location.set(place);
      });
  }

  ngOnDestroy(): void {
    this.queries.complete();
    this.picks.complete();
  }

  protected onQuery(value: string): void {
    this.failed.set(false);
    this.queries.next(value);
  }

  protected onResult(result: NominatimResult): void {
    // the map also emits `pick`, which fills the selected-location panel
    this.map()?.show(result);
    this.closeDrawerOnPhone();
  }

  /** basemap switcher - 'osm' (renderd) or a tileserver-gl GL style */
  protected onBasemap(id: string): void {
    this.basemap.set(id as BasemapId);
    this.closeDrawerOnPhone();
  }

  protected toggleDrawer(): void {
    this.drawerOpen.update((open) => !open);
  }

  protected closeDrawer(): void {
    this.drawerOpen.set(false);
  }

  /** the drawer covers the map - on phones reveal the result after acting */
  private closeDrawerOnPhone(): void {
    if (window.matchMedia('(max-width: 991.98px)').matches) {
      this.drawerOpen.set(false);
    }
  }

  protected onPick(pick: MapPick): void {
    this.picked.set(pick);
    this.picks.next(pick);
  }

  protected onClearLocation(): void {
    this.map()?.clearPick();
    this.picked.set(null);
    this.location.set(null);
    this.located.set(false);
    this.locationFailed.set(false);
    this.locating.set(false);
  }

  /** deep link to the OSM object Nominatim matched (or the map at that point) */
  protected osmUrl(place: NominatimPlace): string {
    return place.osm_type && place.osm_id
      ? `https://www.openstreetmap.org/${place.osm_type}/${place.osm_id}`
      : `https://www.openstreetmap.org/#map=18/${place.lat}/${place.lon}`;
  }

  /** switchMap cancels the previous request, so typing stays <= 1 req/s */
  private search(term: string) {
    const query = term.trim();
    if (query.length < MIN_QUERY_LENGTH) {
      return of<NominatimResult[]>([]);
    }
    const params = new HttpParams()
      .set('q', query)
      .set('format', 'jsonv2')
      .set('limit', String(MAX_RESULTS));
    return this.http.get<NominatimResult[]>(SEARCH_URL, { params }).pipe(
      catchError(() => {
        this.failed.set(true);
        return of<NominatimResult[]>([]);
      }),
      tap(() => this.searched.set(true)),
    );
  }

  /**
   * Reverse geocode a point. `zoom` follows the map zoom (plus
   * REVERSE_ZOOM_OFFSET) so the answer matches what the user is looking at:
   * a city/village at low zoom, the street or POI at z14+.
   */
  private reverse(pick: MapPick) {
    const zoom = Math.min(
      REVERSE_ZOOM_MAX,
      Math.max(REVERSE_ZOOM_MIN, Math.round(pick.zoom) + REVERSE_ZOOM_OFFSET),
    );
    const params = new HttpParams()
      .set('lat', pick.lat.toFixed(6))
      .set('lon', pick.lon.toFixed(6))
      .set('format', 'jsonv2')
      .set('addressdetails', '1')
      .set('zoom', String(zoom));
    return this.http.get<NominatimResponse>(REVERSE_URL, { params }).pipe(
      // "nothing mapped here" is a 200 with {"error": "Unable to geocode"}
      map((body): ReverseOutcome =>
        'error' in body ? { place: null, failed: false } : { place: body, failed: false },
      ),
      catchError(() => of<ReverseOutcome>({ place: null, failed: true })),
    );
  }
}

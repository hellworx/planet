/** One Nominatim search result (jsonv2) - only the fields the demo uses. */
export interface NominatimResult {
  place_id: number;
  osm_type: string;
  osm_id: number;
  lat: string;
  lon: string;
  display_name: string;
  name?: string;
  category?: string;
  type?: string;
  addresstype?: string;
  importance?: number;
  /** [south, north, west, east] as strings */
  boundingbox: string[];
}

/**
 * Structured address of a reverse geocode result. The keys depend on the
 * place (road / city_block / quarter / suburb / village / city / county /
 * state / postcode / country / country_code / ISO3166-2-lvl4 ...), so it is
 * deliberately kept open.
 */
export interface NominatimAddress {
  [key: string]: string;
}

/** One Nominatim reverse result (jsonv2 + addressdetails). */
export interface NominatimPlace {
  place_id: number;
  osm_type?: string;
  osm_id?: number;
  lat: string;
  lon: string;
  display_name: string;
  /** often an empty string - fall back to display_name */
  name?: string;
  category?: string;
  type?: string;
  addresstype?: string;
  address?: NominatimAddress;
  boundingbox?: string[];
}

/** Nominatim answers 200 with this body when nothing is mapped at the point. */
export interface NominatimError {
  error: string;
}

export type NominatimResponse = NominatimPlace | NominatimError;

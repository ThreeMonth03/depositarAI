import type { Facts } from "./facts";
import { Details } from "./parts";

/** What the counts of countries hold, in both languages. */
export const chinese = ({ countsCountries, keepsAddresses }: Facts) => ({
  id: "country-counts",
  heading: "國家或地區統計",
  content: (
    <>
      {countsCountries === undefined ? (
        <p data-promise="country-counts-unknown">
          目前無法顯示網站是否統計請求來自哪些國家或地區。如有統計，統計服務會以網站內的資料庫查詢
          IP 位址所屬的國家或地區，統計只有各地的請求數。
        </p>
      ) : keepsAddresses === false ? (
        <p data-promise="country-totals-only">
          網站會統計請求來自哪些國家或地區。統計服務以網站內的資料庫查詢 IP
          位址所屬的國家或地區，將次數加一後，隨即丟棄 IP
          位址。統計只有各地的請求數。
        </p>
      ) : (
        <p data-promise="country-totals-beside-addresses">
          網站會統計請求來自哪些國家或地區。統計服務以網站內的資料庫查詢 IP
          位址所屬的國家或地區。統計只有各地的請求數，但 IP 位址仍保存在
          <a href="#access-logs">連線紀錄</a>中。
        </p>
      )}
      <Details label="計入和不計入的請求">
        <p>
          {keepsAddresses === false && "來自內部網路的請求只傳送固定標記，"}
          健康檢查不計入。查不出國家或地區的請求，歸入「私有或未知」。速度過快、超過上限或遭封鎖的請求只抽樣計入，因此數字無法用來推算訪客人數。
        </p>
      </Details>
    </>
  ),
});

export const english = ({ countsCountries, keepsAddresses }: Facts) => ({
  id: "country-counts",
  heading: "Country or region counts",
  content: (
    <>
      {countsCountries === undefined ? (
        <p data-promise="country-counts-unknown">
          We can’t show at the moment whether the site counts from which
          countries or regions requests come. If it does, an internal service
          looks up the IP address in a database of our own, and the count has
          only the number of requests for each place.
        </p>
      ) : keepsAddresses === false ? (
        <p data-promise="country-totals-only">
          The site counts from which countries or regions requests come. An
          internal service looks up the IP address in a database of our own,
          adds one to the count and then discards the address. Only the number
          of requests for each place is kept.
        </p>
      ) : (
        <p data-promise="country-totals-beside-addresses">
          The site counts from which countries or regions requests come. An
          internal service looks up the IP address in a database of our own. The
          count has only the number of requests for each place, but the address
          itself stays in the <a href="#access-logs">connection logs</a>.
        </p>
      )}
      <Details label="Which requests count">
        <p>
          {keepsAddresses === false
            ? "For requests from private networks, only a fixed mark is sent, and automatic"
            : "Automatic"}{" "}
          health checks aren’t counted. Requests without a known place are
          counted as “private or unknown”. Of the requests that were too fast,
          beyond a limit or blocked, only a sample is counted, so the numbers
          can’t tell how many visitors there were.
        </p>
      </Details>
    </>
  ),
});

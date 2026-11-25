# Erply Discovery Report

Generated: 2026-11-11T20:09:47+00:00 UTC  
Mode: read-only, small samples only. No credentials, session keys, raw records, customer values, product values, or document values are included.

## Scope and confidence

This report reflects the account and permissions used for this run. `AVAILABLE_IN_ERPLY` means a relevant field was observed in a successful small response; it does not assert population completeness. `NOT_FOUND` means it was not observed in this run, not that it cannot exist elsewhere in Erply. Re-run after permissions/configuration changes.

Requests made: `getAllowedWarehouses` × 1, `getProductStock` × 4, `getProducts` × 2, `getPurchaseDocuments` × 1, `getSalesDocuments` × 2, `getWarehouses` × 1, `verifyUser` × 1. Each document/product response was capped at 10 records; warehouse stock was sampled for at most 20 warehouses.

## Authentication and permission checks

Authentication: **SUCCESS**  
Successful read probes: **11** / **11**

### API permission or request errors

_None observed._

## Warehouses

- `1` — Põhiladu
- `2` — POLAND
- `3` — GRL Poland
- `4` — GLA Pooland

## Required KTS Supply Planner inputs

| Input | Classification | Evidence / interpretation |
| --- | --- | --- |
| Warehouses (ID and name) | AVAILABLE_IN_ERPLY | getWarehouses/getAllowedWarehouses |
| Product ID | AVAILABLE_IN_ERPLY | product sample |
| SKU / product code | AVAILABLE_IN_ERPLY | product sample |
| EAN / UPC | AVAILABLE_IN_ERPLY | product sample |
| Product name | AVAILABLE_IN_ERPLY | product sample |
| Brand | AVAILABLE_IN_ERPLY | product sample |
| Supplier | AVAILABLE_IN_ERPLY | product sample |
| Weight | AVAILABLE_IN_ERPLY | product sample |
| Dimensions | AVAILABLE_IN_ERPLY | product sample |
| Package information | AVAILABLE_IN_ERPLY | product sample with getPackageInfo=1 |
| Purchase price / suggested cost | AVAILABLE_IN_ERPLY | product/stock sample |
| FIFO / inventory-cost fields | AVAILABLE_IN_ERPLY | product/stock sample |
| Physical stock | AVAILABLE_IN_ERPLY | getProductStock |
| Reserved stock | AVAILABLE_IN_ERPLY | getProductStock(getAmountReserved=1) |
| Available stock | AVAILABLE_IN_ERPLY | derived: amountInStock − amountReserved |
| Zero-stock SKU inclusion | NEEDS_BUSINESS_CONFIRMATION | Erply documents that normal stock sync omits zero stock; validate desired source/semantics |
| Sales document dates and types | AVAILABLE_IN_ERPLY | earliest/latest small sample |
| Sales warehouse | AVAILABLE_IN_ERPLY | sales sample |
| Sales customer | AVAILABLE_IN_ERPLY | sales sample; Erply uses clientID/clientName |
| Sales SKU/product rows and quantities | AVAILABLE_IN_ERPLY | sales rows sample |
| Returns / credits | AVAILABLE_IN_ERPLY | CREDITINVOICE/type fields sample |
| Purchase supplier | AVAILABLE_IN_ERPLY | purchase-order sample |
| Purchase SKU and ordered quantity | AVAILABLE_IN_ERPLY | purchase rows sample |
| Purchase received quantity | PARTIALLY_AVAILABLE | purchase-order rows / status sample |
| Purchase status/date/warehouse | AVAILABLE_IN_ERPLY | purchase-order sample |
| ETA / expected delivery | AVAILABLE_IN_ERPLY | purchase rows sample |
| Purchase outstanding / open quantity | NEEDS_BUSINESS_CONFIRMATION | requires a business-validated reconciliation rule between PRCORDER and receipts/invoices |

## Observed field names (no values)

### Product catalogue

Records reported by API: `5368`; sample returned: `10`.  
Fields: `FIFOCost`, `active`, `added`, `addedByUsername`, `alcoholPercentage`, `backbarCharges`, `batches`, `brandID`, `brandName`, `cashierMustEnterPrice`, `categoryID`, `categoryName`, `cleanupTimeInMinutes`, `code`, `code2`, `code3`, `containerID`, `cost`, `countryOfOriginID`, `description`, `descriptionENG`, `descriptionFIN`, `descriptionRUS`, `displayedInWebshop`, `exciseDeclaration`, `exciseFermentedProductOver6`, `exciseFermentedProductUnder6`, `exciseIntermediateProduct`, `exciseOtherAlcohol`, `excisePackaging`, `exciseWineOver6`, `grossWeight`, `groupID`, `groupName`, `hasQuickSelectButton`, `hasSerialNumbers`, `height`, `isGiftCard`, `isLotProduct`, `isRegularGiftCard`, `isUsedProduct`, `itemLevelPromotionsDisabled`, `lastModified`, `lastModifiedByUsername`, `length`, `lengthInMinutes`, `locationInWarehouseID`, `locationInWarehouseName`, `locationInWarehouseText`, `longAttributes`, `longdesc`, `longdescENG`, `longdescFIN`, `longdescRUS`, `manufacturerName`, `name`, `netWeight`, `nonDiscountable`, `nonRefundable`, `nonStockProduct`, `packagingType`, `price`, `priceWithVat`, `priorityGroupID`, `productID`, `productPackages`, `purchasePrice`, `registryNumber`, `reorderMultiple`, `revenueAccount`, `rewardPointsNotAllowed`, `seriesID`, `seriesName`, `serviceDuration`, `setupTimeInMinutes`, `shelfLifeDays`, `soldInPackages`, `status`, `supplierCode`, `supplierID`, `supplierName`, `taxFree`, `type`, `unitID`, `unitName`, `vatrate`, `vatrateID`, `volume`, `walkInService`, `warehouses`, `width`

Thermex discovery used the documented `searchName=Thermex` filter. API-reported matches: `87`; sample returned: `10`. Treat this as a **name/code/EAN search count**, not a confirmed brand count, until KTS confirms how Thermex is represented.

### Stock by warehouse

Observed stock fields: `amountInStock`, `amountReserved`, `averageCost`, `averagePurchasePrice`, `productID`, `suggestedPurchasePrice`

Per-warehouse probe summaries (no quantities):

- `1` — Põhiladu: API total `10`, sample `10`
- `2` — POLAND: API total `10`, sample `10`
- `3` — GRL Poland: API total `10`, sample `10`
- `4` — GLA Pooland: API total `10`, sample `10`

### Sales history

Earliest matching document date observed: `2021-03-01`. Latest matching document date observed: `2026-11-11`. This is a boundary probe, not a full history export.  
Observed document fields: `address`, `addressID`, `advancePayment`, `advancePaymentPercent`, `algorithmVersion`, `algorithmVersionCalculated`, `baseDocuments`, `clientCardNumber`, `clientEmail`, `clientFactoringContractNumber`, `clientID`, `clientName`, `clientPaysViaFactoring`, `confirmed`, `contactID`, `contactName`, `contractID`, `contractReferenceNumber`, `creditDocuments`, `creditInvoiceType`, `currencyCode`, `currencyRate`, `customNumber`, `customReferenceNumber`, `date`, `deliveryDate`, `deliveryTerms`, `deliveryTermsID`, `deliveryTermsLocation`, `deliveryTypeID`, `deliveryTypeName`, `documentURL`, `eInvoiceBuyerID`, `ediStatus`, `ediText`, `employeeID`, `employeeName`, `euInvoiceType`, `followUpDocuments`, `fulfillmentStatus`, `hideAmounts`, `hidePaymentDays`, `hidePrices`, `hideTotal`, `id`, `internalNotes`, `inventoryTransactionDate`, `invoiceLink`, `invoiceState`, `isCashInvoice`, `isFactoringInvoice`, `jdoc`, `lastModified`, `lastModifierUsername`, `netTotal`, `netTotalsByRate`, `netTotalsByTaxRate`, `notes`, `number`, `numberSuffix`, `orderArrived`, `orderInvoiced`, `otherCommissionReceivers`, `packerID`, `packingUnitsDescription`, `paid`, `paymentDays`, `paymentStatus`, `paymentType`, `paymentTypeID`, `penalty`, `periodEndDate`, `periodStartDate`, `pointOfSaleID`, `pointOfSaleName`, `pricelistID`, `printDiscounts`, `printWithOriginalProductNames`, `priority`, `projectID`, `purchaseOrderDone`, `receiptLink`, `referenceNumber`, `reserveGoods`, `reserveGoodsUntilDate`, `rounding`, `rows`, `shipToAddress`, `shipToAddressID`, `shipToContactID`, `shipToContactName`, `shipToID`, `shipToName`, `shippingDate`, `taxExemptCertificateNumber`, `taxOfficeID`, `time`, `total`, `trackingNumber`, `transactionTypeID`, `transactionTypeName`, `transportTypeID`, `transportTypeName`, `triangularTransaction`, `type`, `vatTotal`, `vatTotalsByRate`, `vatTotalsByTaxRate`, `warehouseID`, `warehouseName`, `webShopOrderNumbers`, `workOrderID`  
Observed row fields: `amount`, `amountInPackage`, `amountOfPackages`, `barcode`, `billingEndDate`, `billingStartDate`, `billingStatementID`, `campaignIDs`, `code`, `containerAmount`, `containerID`, `deliveryDate`, `discount`, `employeeID`, `finalNetPrice`, `finalPriceWithVAT`, `itemName`, `jdoc`, `nonRefundable`, `nonTaxablePrice`, `originalPriceIsZero`, `packageID`, `packageType`, `packageTypeID`, `premiseID`, `price`, `productBrandID`, `productCode`, `productGroupID`, `productID`, `returnReasonID`, `revenueAccount`, `rowID`, `rowNetTotal`, `rowTotal`, `rowVAT`, `serviceID`, `sourceWaybillID`, `stableRowID`, `unit`, `unitID`, `vatrateID`  
Observed document types in the two samples: `CREDITINVOICE`, `INVWAYBILL`, `OFFER`

### Purchase orders/documents

Open-PO probe used `type=PRCORDER` and statuses `PENDING,PARTIALLY_RECEIVED,READY,RECEIVED`. Records reported by API: `1462`; sample returned: `10`.  
Observed document fields: `additionalCosts`, `additionalCostsCurrencyId`, `additionalCostsCurrencyRate`, `additionalCostsDividedBy`, `address`, `addressID`, `attributes`, `baseDocuments`, `baseToDocuments`, `confirmed`, `contactID`, `contactName`, `costTotal`, `currencyCode`, `currencyRate`, `date`, `deliveryAddressID`, `deliveryTermsID`, `deliveryTermsLocation`, `documentURL`, `ediStatus`, `ediText`, `employeeID`, `employeeName`, `id`, `inventoryTransactionDate`, `invoiceLink`, `jdoc`, `lastModified`, `netTotal`, `netTotalForAccounting`, `netTotalsByTaxRate`, `notes`, `number`, `paid`, `paymentDays`, `projectID`, `reasonID`, `referenceNumber`, `regnumber`, `rounding`, `rows`, `stateID`, `status`, `supplierGroupID`, `supplierID`, `supplierID2`, `supplierName`, `supplierName2`, `time`, `total`, `totalForAccounting`, `transactionTypeID`, `transportTypeID`, `triangularTransaction`, `type`, `vatTotal`, `vatTotalsByTaxRate`, `warehouseID`, `warehouseName`  
Observed row fields: `amount`, `amountInPackage`, `amountOfPackages`, `code`, `code2`, `costTotal`, `deliveryDate`, `discount`, `itemName`, `jdoc`, `packageID`, `packageType`, `packageTypeID`, `price`, `productID`, `serviceID`, `stableRowID`, `supplierPriceListImportCode`, `supplierPriceListNotes`, `supplierPriceListSupplierCode`, `unitCost`, `unitID`, `unitName`, `vatrateID`

## Data-quality observations

- Field presence is sampled only; measure null/blank rates before using a field operationally.
- Erply documents that `getProductStock` normally omits zero-stock products. A planner must explicitly define which zero-stock SKUs are in scope.
- `amountInStock` includes reserved stock; available stock is derived as `amountInStock - amountReserved` when both are returned.
- Purchase-order status alone is not accepted as a reliable open-quantity calculation. Receipt/invoice linkage, partial receipts, cancellations and manual status changes need validation.
- Sales/purchase dates and document types need business interpretation (for example, which confirmations and credits affect demand).

## Questions for KTS / Anatoliy

1. Is Thermex always stored as the Erply brand, or can it appear only in names, supplier codes, groups, or custom fields?
2. Which product statuses, warehouses, and zero-stock SKUs belong in supply planning?
3. Which stock definition should drive planning: physical, available after reservations, or another operational rule?
4. Which sales documents represent demand, and how should returns, credit invoices, cancellations, and unfulfilled orders be treated?
5. What is the source of truth for received quantity and open quantity on a PO: Erply PO rows, linked purchase documents, warehouse receipts, or a manual process?
6. What does ETA mean operationally, and is Erply's row `deliveryDate` populated and maintained for purchase orders?
7. Are customer identifiers needed at all for planning, or should discovery/production reporting avoid them entirely?

## Official API references

- [Authentication / cURL example](https://learn-api.erply.com/getting-started/curl)
- [getProducts](https://learn-api.erply.com/requests/getproducts)
- [getProductStock](https://learn-api.erply.com/requests/getproductstock)
- [getSalesDocuments](https://learn-api.erply.com/requests/getsalesdocuments)
- [getPurchaseDocuments](https://learn-api.erply.com/requests/getpurchasedocuments)

## Final estimation checks

Generated: 2026-11-11T20:53:14+00:00 UTC. This final pass used only `verifyUser`, `getAllowedWarehouses`, `getWarehouses`, `getBrands`, `getProducts`, and `getPurchaseDocuments`. No customer or commercial record values, supplier prices, credentials, or session keys are included.

### Authentication and errors

Authentication: **SUCCESS**

_None observed._

### Thermex brand and catalogue completeness

Exact brand `Thermex`: **AVAILABLE_IN_ERPLY**; brand ID `18`; API-reported product count `46`.

Completeness scan processed `46` of `46` Thermex products (complete: **yes**).

| Field | Populated | Completeness |
| --- | ---: | ---: |
| Supplier / manufacturer | 46 / 46 | 100.0% |
| Gross weight | 46 / 46 | 100.0% |
| Dimensions (length + width + height) | 46 / 46 | 100.0% |
| Package information | 0 / 46 | 0.0% |
| Purchase price | 46 / 46 | 100.0% |
| FIFO cost | 46 / 46 | 100.0% |
| reorderMultiple | 46 / 46 | 100.0% |

Population definitions: supplier/manufacturer is populated when at least one of `supplierID`, `supplierName`, or `manufacturerName` is present; dimensions require all of `length`, `width`, and `height`; package information requires non-empty `productPackages`. Numeric zero is counted as populated, not missing.

### Relevant/open Thermex purchase orders

Definition of open: `PRCORDER` with status `PENDING`, `PARTIALLY_RECEIVED`, or `READY` (not `RECEIVED`). Processed `149` of `149` matching PO documents (complete: **yes**).

Thermex-matched PO documents: `3`; Thermex PO rows: `9`; rows with `deliveryDate`: `9`; completeness: **100.0%**.

Received/open quantity is intentionally **not** calculated. It remains a KTS business/integration question requiring a validated reconciliation between PO rows and receiving/purchase documents.

### Warehouses requiring business mapping

- `1` — Põhiladu
- `2` — POLAND
- `3` — GRL Poland
- `4` — GLA Pooland

**NEEDS_BUSINESS_CONFIRMATION:** KTS must map `Põhiladu`, `POLAND`, `GRL Poland`, and `GLA Pooland` to planning roles, and confirm the intended treatment and future creation/mapping of the Spain warehouse.

Official API references: [getBrands](https://learn-api.erply.com/requests/getbrands), [getProducts](https://learn-api.erply.com/requests/getproducts), [getPurchaseDocuments](https://learn-api.erply.com/requests/getpurchasedocuments).

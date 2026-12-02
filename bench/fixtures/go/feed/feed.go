// Package feed is what the feed page and the publish endpoint share.
package feed

// Topic is the topic feed pages subscribe to.
const Topic = "feed"

// Item is one post, the Python fixture's {"id", "text"}.
type Item struct {
	ID   int64  `json:"id"`
	Text string `json:"text"`
}
